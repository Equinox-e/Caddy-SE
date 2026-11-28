//go:build linux && native_http_research

package vpnruntime

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

const researchHTTPConfig = `{"admin":{"listen":"127.0.0.1:28001"},"apps":{"http":{"servers":{"fast":{"listen":[":28002"],"routes":[{"handle":[{"handler":"reverse_proxy","upstreams":[{"dial":"127.0.0.1:28003"}]}]}]},"fallback":{"listen":[":28004"],"routes":[{"handle":[{"handler":"static_response","body":"keep","headers":{"X-Go-Fallback":["yes"]}}]}]}}},"layer4":{"servers":{"keep":{"listen":[":28005"],"routes":[]}}}},"logging":{"logs":{"default":{"level":"ERROR"}}}}`

func TestNativeHTTPSReusePortListeners(t *testing.T) {
	listeners, err := nativeHTTPListeners(nativeHTTPRoute{network: "tcp4", listen: "127.0.0.1:0"}, 2)
	for _, listener := range listeners {
		defer listener.Close()
	}
	if err != nil || len(listeners) != 2 {
		t.Fatalf("opening listener group: found %d listeners, error %v", len(listeners), err)
	}
	var addresses [2]unix.Sockaddr
	var stats [2]os.FileInfo
	for i, listener := range listeners {
		fd := int(listener.Fd())
		addresses[i], err = unix.Getsockname(fd)
		if err != nil {
			t.Fatal(err)
		}
		reuse, err := unix.GetsockoptInt(fd, unix.SOL_SOCKET, unix.SO_REUSEPORT)
		if err != nil || reuse != 1 {
			t.Fatalf("listener %d reuse port: got %d, error %v", i, reuse, err)
		}
		stats[i], err = listener.Stat()
		if err != nil {
			t.Fatal(err)
		}
	}
	a, okA := addresses[0].(*unix.SockaddrInet4)
	b, okB := addresses[1].(*unix.SockaddrInet4)
	if !okA || !okB || *a != *b || a.Port == 0 || os.SameFile(stats[0], stats[1]) {
		t.Fatalf("expected separate sockets on one address, got %#v and %#v", addresses[0], addresses[1])
	}
}

func TestControllerConfigKeepsOnlyFullyNativeApplications(t *testing.T) {
	input := []byte(`{"admin":{"listen":"127.0.0.1:2019","config":{"persist":false}},"apps":{"http":{"servers":{}},"layer4":{"servers":{}}}}`)
	output, eligible, err := controllerConfig(input)
	if err != nil || !eligible || !bytes.Equal(output, []byte(`{"admin":{"config":{"persist":false},"listen":"127.0.0.1:2019"}}`)) {
		t.Fatal("eligible controller configuration was not projected", eligible, err, string(output))
	}
	for _, unsupported := range []string{
		researchHTTPConfig,
		`{"apps":{"http":{"servers":{}},"tls":{}}}`,
		`{"apps":{"http":{"servers":{},"grace_period":"5s"}}}`,
		`{"admin":{"identity":{}},"apps":{"http":{"servers":{}}}}`,
		`{"logging":{"logs":{"default":{"writer":{"output":"file"}}}},"apps":{"http":{"servers":{}}}}`,
	} {
		if _, eligible, err := controllerConfig([]byte(unsupported)); eligible || err != nil {
			t.Fatal("a configuration requiring full Caddy was not preserved", unsupported, err)
		}
	}
}

func TestNativeHTTPCompilerStaticResponseAndFallback(t *testing.T) {
	for _, body := range []string{"", "ordinary-control-http", "[1,2]", "[]", "nul\x00byte", strings.Repeat("x", 2048)} {
		t.Run(body[:min(len(body), 16)], func(t *testing.T) {
			root, _ := decode([]byte(researchHTTPConfig))
			server := object(object(object(object(root["apps"])["http"])["servers"])["fast"])
			server["routes"] = []any{map[string]any{"handle": []any{map[string]any{"handler": "static_response", "body": body, "status_code": json.Number("200")}}}}
			input, _ := json.Marshal(root)
			_, routes, err := compileNativeHTTP(input)
			if err != nil || len(routes) != 1 || !routes[0].static || routes[0].body != body {
				t.Fatal(err, routes)
			}
			want := byte(1)
			if body == "" {
				want = 0
			} else if body == "[1,2]" {
				want = 2
			}
			if routes[0].bodyType != want {
				t.Fatal("content type differs", routes[0].bodyType, want)
			}
		})
	}
	for _, h := range []map[string]any{
		{"handler": "static_response", "body": "{http.request.uri}"},
		{"handler": "static_response", "body": strings.Repeat("x", 2049)},
		{"handler": "static_response", "status_code": json.Number("201")},
		{"handler": "static_response", "close": true},
		{"handler": "static_response", "abort": true},
	} {
		root, _ := decode([]byte(researchHTTPConfig))
		server := object(object(object(object(root["apps"])["http"])["servers"])["fast"])
		server["routes"] = []any{map[string]any{"handle": []any{h}}}
		input, _ := json.Marshal(root)
		if output, routes, err := compileNativeHTTP(input); err != nil || len(routes) != 0 || !bytes.Equal(input, output) {
			t.Fatal("unsupported static semantics extracted", err, routes)
		}
	}
}

func TestNativeHTTPCompilerPreservesOtherAppsAndInput(t *testing.T) {
	input := []byte(researchHTTPConfig)
	before := bytes.Clone(input)
	residual, routes, err := compileNativeHTTP(input)
	if err != nil || len(routes) != 1 || routes[0].name != "fast" || routes[0].listen != ":28002" || routes[0].upstream != "127.0.0.1" || routes[0].port != 28003 {
		t.Fatalf("%v %#v", err, routes)
	}
	if !bytes.Equal(input, before) {
		t.Fatal("input modified")
	}
	original, _ := decode(input)
	compiled, _ := decode(residual)
	for _, key := range []string{"admin", "logging"} {
		a, _ := json.Marshal(original[key])
		b, _ := json.Marshal(compiled[key])
		if !bytes.Equal(a, b) {
			t.Fatal("other root feature changed", key)
		}
	}
	a, _ := json.Marshal(object(original["apps"])["layer4"])
	b, _ := json.Marshal(object(compiled["apps"])["layer4"])
	if !bytes.Equal(a, b) {
		t.Fatal("VPN app changed")
	}
	servers := object(object(object(compiled["apps"])["http"])["servers"])
	if len(servers) != 1 || servers["fallback"] == nil {
		t.Fatal("fallback removed", servers)
	}
	state := &nativeHTTPRuntime{hash: sha256.Sum256(residual)}
	if _, _, err := state.PlanReload(residual); (err != nil) != controllerOnly {
		t.Fatal("unexpected full/controller reload result", err)
	}
	if _, _, err := state.PlanReload(input); err == nil || (!controllerOnly && !strings.Contains(err.Error(), "restart")) {
		t.Fatal("changed config accepted", err)
	}
}

func TestNativeHTTPReloadPlansOnlyExistingListeners(t *testing.T) {
	input := []byte(researchHTTPConfig)
	residual, routes, err := compileNativeHTTP(input)
	if err != nil || len(routes) != 1 {
		t.Fatal(err, routes)
	}
	state := &nativeHTTPRuntime{routes: routes, hash: sha256.Sum256(residual)}
	changed := bytes.Replace(input, []byte("127.0.0.1:28003"), []byte("127.0.0.1:28006"), 1)
	filtered, commit, err := state.PlanReload(changed)
	if controllerOnly {
		if err == nil || commit != nil {
			t.Fatal("controller accepted unsupported residual", err)
		}
	} else if err != nil || commit == nil || !bytes.Equal(filtered, residual) || state.routes[0].port != 28003 {
		t.Fatal("expected a side-effect-free backend replacement plan", err)
	}
	for _, candidate := range [][]byte{
		bytes.Replace(input, []byte(`":28002"`), []byte(`":28007"`), 1),
		bytes.Replace(input, []byte(`"body":"keep"`), []byte(`"body":"changed"`), 1),
	} {
		if _, commit, err := state.PlanReload(candidate); err == nil || commit != nil {
			t.Fatal("accepted a listener or in-process change", err)
		}
	}
}

func TestNativeHTTPSharedListenerStaysNonblockingAfterExec(t *testing.T) {
	listener, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	file, err := duplicateHTTPListener(listener)
	if err != nil {
		t.Fatal(err)
	}
	defer file.Close()
	child := exec.Command("/bin/true")
	child.ExtraFiles = []*os.File{file}
	if err := child.Run(); err != nil {
		t.Fatal(err)
	}
	flags, err := unix.FcntlInt(file.Fd(), unix.F_GETFL, 0)
	if err != nil || flags&unix.O_NONBLOCK == 0 {
		t.Fatalf("listener lost O_NONBLOCK: flags=%#x err=%v", flags, err)
	}
}

func TestNativeHTTPCompilerRetainsUnsupportedSemantics(t *testing.T) {
	tests := map[string]func(map[string]any){
		"access-log":     func(s map[string]any) { s["logs"] = map[string]any{} },
		"custom-timeout": func(s map[string]any) { s["read_header_timeout"] = "2s" },
		"protocols":      func(s map[string]any) { s["protocols"] = []any{"h2c"} },
		"TLS":            func(s map[string]any) { s["tls_connection_policies"] = []any{map[string]any{}} },
		"HTTPS-port":     func(s map[string]any) { s["listen"] = []any{":443"} },
		"hostname-bind":  func(s map[string]any) { s["listen"] = []any{"localhost:28002"} },
		"port-range":     func(s map[string]any) { s["listen"] = []any{":28002-28003"} },
		"multi-listener": func(s map[string]any) { s["listen"] = []any{":28002", ":28006"} },
		"host-match": func(s map[string]any) {
			object(array(s["routes"])[0])["match"] = []any{map[string]any{"host": []any{"test.invalid"}}}
		},
		"middleware": func(s map[string]any) {
			r := object(array(s["routes"])[0])
			r["handle"] = append(array(r["handle"]), map[string]any{"handler": "headers"})
		},
		"custom-transport": func(s map[string]any) {
			object(array(object(array(s["routes"])[0])["handle"])[0])["transport"] = map[string]any{"protocol": "http"}
		},
		"remote-upstream": func(s map[string]any) {
			object(array(object(array(object(array(s["routes"])[0])["handle"])[0])["upstreams"])[0])["dial"] = "192.0.2.1:28003"
		},
		"IPv6-upstream": func(s map[string]any) {
			object(array(object(array(object(array(s["routes"])[0])["handle"])[0])["upstreams"])[0])["dial"] = "[::1]:28003"
		},
	}
	for name, mutate := range tests {
		t.Run(name, func(t *testing.T) {
			root, _ := decode([]byte(researchHTTPConfig))
			servers := object(object(object(root["apps"])["http"])["servers"])
			mutate(object(servers["fast"]))
			input, _ := json.Marshal(root)
			residual, routes, err := compileNativeHTTP(input)
			if err != nil || len(routes) != 0 || !bytes.Equal(input, residual) {
				t.Fatalf("unsupported config changed: %v %#v", err, routes)
			}
		})
	}
}

func TestNativeHTTPCompilerNestedCaddyfileRouteAndTLSFallback(t *testing.T) {
	root, _ := decode([]byte(researchHTTPConfig))
	servers := object(object(object(root["apps"])["http"])["servers"])
	s := object(servers["fast"])
	s["routes"] = []any{map[string]any{"handle": []any{map[string]any{"handler": "subroute", "routes": s["routes"]}}, "terminal": true}}
	input, _ := json.Marshal(root)
	if _, routes, err := compileNativeHTTP(input); err != nil || len(routes) != 1 {
		t.Fatal(err, routes)
	}
	object(root["apps"])["tls"] = map[string]any{}
	input, _ = json.Marshal(root)
	if residual, routes, err := compileNativeHTTP(input); err != nil || len(routes) != 0 || !bytes.Equal(input, residual) {
		t.Fatal("TLS configuration selected", err, routes)
	}
}

func TestNativeHTTPWorkerExitAndPartialStartCleanup(t *testing.T) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	listener.Close()
	r := &nativeHTTPRuntime{binary: "/bin/false", routes: []nativeHTTPRoute{{network: "tcp4", listen: address, upstream: "127.0.0.1", port: 28003}}, done: make(chan error, 1)}
	defer r.Close()
	if err := r.Start(); err == nil || !strings.Contains(err.Error(), "readiness") {
		t.Fatal("worker exit before readiness accepted", err)
	}
	select {
	case err := <-r.Done():
		if err == nil {
			t.Fatal("worker exit not reported")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("worker exit not observed")
	}
	r.Close()
	r.Close()
	listener, err = net.Listen("tcp4", address)
	if err != nil {
		t.Fatal("listener leaked", err)
	}
	defer listener.Close()
	r = &nativeHTTPRuntime{binary: "/bin/false", routes: []nativeHTTPRoute{{network: "tcp4", listen: address}}, done: make(chan error, 1)}
	if err := r.Start(); err == nil {
		t.Fatal("occupied listener accepted")
	}
	r.Close()
}

func TestTerminalHTTPRequiresDisabledAdminAndSupportedServers(t *testing.T) {
	const input = `{"admin":{"disabled":true},"apps":{"http":{"servers":{"probe":{"listen":["127.0.0.1:8080"],"routes":[{"handle":[{"handler":"static_response","body":"fixture"}]}]}}},"layer4":{"servers":{}}}}`
	residual, routes, err := selectTerminalHTTP([]byte(input))
	if err != nil || len(routes) != 1 || routes[0].listen != "127.0.0.1:8080" || routes[0].body != "fixture" {
		t.Fatalf("unexpected terminal selection: %#v, %v", routes, err)
	}
	root, err := decode(residual)
	if err != nil || len(object(root["apps"])) != 1 || object(root["apps"])["layer4"] == nil {
		t.Fatalf("unexpected residual configuration: %s, %v", residual, err)
	}
	proxy := strings.Replace(input, `{"handler":"static_response","body":"fixture"}`,
		`{"handler":"reverse_proxy","upstreams":[{"dial":"127.0.0.1:8081"}]}`, 1)
	_, routes, err = selectTerminalHTTP([]byte(proxy))
	if err != nil || len(routes) != 1 || routes[0].upstream != "127.0.0.1" || routes[0].port != 8081 {
		t.Fatalf("unexpected terminal proxy selection: %#v, %v", routes, err)
	}
	root, err = decode([]byte(input))
	if err != nil {
		t.Fatal(err)
	}
	proxyRoot, err := decode([]byte(proxy))
	if err != nil {
		t.Fatal(err)
	}
	httpServers := object(object(object(root["apps"])["http"])["servers"])
	proxyServer := object(object(object(object(proxyRoot["apps"])["http"])["servers"])["probe"])
	proxyServer["listen"] = []string{"127.0.0.1:8082"}
	httpServers["reverse"] = proxyServer
	mixed, err := json.Marshal(root)
	if err != nil {
		t.Fatal(err)
	}
	_, routes, err = selectTerminalHTTP(mixed)
	if err != nil || len(routes) != 2 || routes[0].body != "fixture" || routes[1].upstream != "127.0.0.1" {
		t.Fatalf("unexpected mixed terminal selection: %#v, %v", routes, err)
	}

	for _, modified := range []string{
		strings.Replace(input, "true", "false", 1),
		strings.Replace(input, `"disabled":true`, `"disabled":true,"listen":"localhost:2019"`, 1),
		strings.Replace(input, `"body":"fixture"`, `"body":"{http.request.uri}"`, 1),
		strings.Replace(proxy, "127.0.0.1:8081", "192.0.2.8:8081", 1),
		researchHTTPConfig,
	} {
		output, routes, err := selectTerminalHTTP([]byte(modified))
		if err != nil || len(routes) != 0 || !bytes.Equal(output, []byte(modified)) {
			t.Fatalf("unexpected fallback result: %s, %#v, %v", output, routes, err)
		}
	}
}

// Real workers must share accepts and retain existing TLS connections on reload.
func TestNativeHTTP1MultiCoreLifecycle(t *testing.T) {
	// The controller owns the group budget even if the parent has stale metadata.
	t.Setenv("BEDOLAGA_HTTP_WORKER_COUNT", "stale-parent-value")
	t.Setenv("BEDOLAGA_HTTP_WORKER_INDEX", "stale-parent-index")
	worker := os.Getenv("BEDOLAGA_HTTP_TLS_TEST_BINARY")
	if worker == "" {
		t.Skip("set BEDOLAGA_HTTP_TLS_TEST_BINARY to the qualified TLS worker")
	}
	for _, cores := range []int{1, 2} {
		t.Run(strconv.Itoa(cores), func(t *testing.T) {
			runtime.LockOSThread()
			defer runtime.UnlockOSThread()
			previous := runtime.GOMAXPROCS(cores)
			defer runtime.GOMAXPROCS(previous)
			origin := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "worker-reload-integrity") }))
			defer origin.Close()
			address := strings.TrimPrefix(origin.URL, "http://")
			_, portText, err := net.SplitHostPort(address)
			if err != nil {
				t.Fatal(err)
			}
			port, _ := strconv.Atoi(portText)
			dir := t.TempDir()
			certPath, keyPath := filepath.Join(dir, "cert.pem"), filepath.Join(dir, "key.pem")
			cert, key := nativeTLSFixture(t, "workers.bench.local", 1)
			if err := os.WriteFile(certPath, cert, 0600); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(keyPath, key, 0600); err != nil {
				t.Fatal(err)
			}
			route := nativeHTTPRoute{network: "tcp4", listen: "127.0.0.1:0", upstream: "127.0.0.1", port: port, tls: nativeHTTPTLS{protocol: "h1", certificate: certPath, key: keyPath, digests: nativeTLSFingerprints(cert, key)}}
			r := &nativeHTTPRuntime{tlsBinary: worker, routes: []nativeHTTPRoute{route}, done: make(chan error, 1)}
			defer r.Close()
			var allowed unix.CPUSet
			if err := unix.SchedGetaffinity(0, &allowed); err != nil {
				t.Fatal(err)
			}
			checkAffinity := func() {
				t.Helper()
				for slot, worker := range r.httpWorkers[0] {
					expected := allowed
					if cores == 2 && allowed.Count() == 2 {
						expected.Zero()
						ordinal := 0
						for cpu := 0; cpu < 1024; cpu++ {
							if allowed.IsSet(cpu) {
								if ordinal == slot {
									expected.Set(cpu)
									break
								}
								ordinal++
							}
						}
					}
					var actual unix.CPUSet
					if err := unix.SchedGetaffinity(worker.command.Process.Pid, &actual); err != nil || actual != expected {
						t.Fatalf("worker %d CPU affinity differs from group policy: %v", slot, err)
					}
				}
			}
			if err := r.Start(); err != nil {
				t.Fatal(err)
			}
			if len(r.httpWorkers) != 1 || len(r.httpWorkers[0]) != cores {
				t.Fatalf("workers=%d, want%d", len(r.workers), cores)
			}
			checkAffinity()
			sock, err := unix.Getsockname(int(r.listeners[0][0].Fd()))
			if err != nil {
				t.Fatal(err)
			}
			listenPort := sock.(*unix.SockaddrInet4).Port
			destination := net.JoinHostPort("127.0.0.1", strconv.Itoa(listenPort))
			roots := x509.NewCertPool()
			roots.AppendCertsFromPEM(cert)
			config := &tls.Config{RootCAs: roots, ServerName: "workers.bench.local", MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13, NextProtos: []string{"http/1.1"}}
			request := func(conn *tls.Conn) {
				t.Helper()
				conn.SetDeadline(time.Now().Add(5 * time.Second))
				if _, err := fmt.Fprintf(conn, "GET / HTTP/1.1\r\nHost: workers.bench.local\r\n\r\n"); err != nil {
					t.Fatal(err)
				}
				response, err := http.ReadResponse(bufio.NewReader(conn), nil)
				if err != nil {
					t.Fatal(err)
				}
				body, err := io.ReadAll(response.Body)
				response.Body.Close()
				if err != nil || string(body) != "worker-reload-integrity" || response.StatusCode != 200 {
					t.Fatalf("bad body=%q err=%v", body, err)
				}
			}
			var connections []*tls.Conn
			defer func() {
				for _, conn := range connections {
					conn.Close()
				}
			}()
			for i := 0; i < 32; i++ {
				conn, err := tls.DialWithDialer(&net.Dialer{Timeout: 5 * time.Second}, "tcp", destination, config)
				if err != nil {
					t.Fatal(err)
				}
				connections = append(connections, conn)
				request(conn)
			}
			tcp, err := os.ReadFile("/proc/net/tcp")
			if err != nil {
				t.Fatal(err)
			}
			inodes := map[string]bool{}
			for _, line := range strings.Split(string(tcp), "\n")[1:] {
				fields := strings.Fields(line)
				if len(fields) > 9 && fields[3] == "01" && strings.HasSuffix(fields[1], fmt.Sprintf(":%04X", listenPort)) {
					inodes["socket:["+fields[9]+"]"] = true
				}
			}
			for _, w := range r.httpWorkers[0] {
				fds, err := os.ReadDir(fmt.Sprintf("/proc/%d/fd", w.command.Process.Pid))
				if err != nil {
					t.Fatal(err)
				}
				count := 0
				for _, fd := range fds {
					target, _ := os.Readlink(fmt.Sprintf("/proc/%d/fd/%s", w.command.Process.Pid, fd.Name()))
					if inodes[target] {
						count++
					}
				}
				if count == 0 {
					t.Fatal("worker accepted no TLS connections")
				}
			}
			cert, key = nativeTLSFixture(t, "workers.bench.local", 2)
			os.WriteFile(certPath, cert, 0600)
			os.WriteFile(keyPath, key, 0600)
			route.tls.digests = nativeTLSFingerprints(cert, key)
			if err := r.replaceHTTPWorkers([]nativeHTTPRoute{route}, []int{0}); err != nil {
				t.Fatal(err)
			}
			if len(r.httpWorkers[0]) != cores {
				t.Fatal("reload changed worker count")
			}
			checkAffinity()
			for _, conn := range connections {
				request(conn)
			}
			roots = x509.NewCertPool()
			roots.AppendCertsFromPEM(cert)
			config.RootCAs = roots
			conn, err := tls.DialWithDialer(&net.Dialer{Timeout: 5 * time.Second}, "tcp", destination, config)
			if err != nil {
				t.Fatal(err)
			}
			defer conn.Close()
			if conn.ConnectionState().PeerCertificates[0].SerialNumber.Int64() != 2 {
				t.Fatal("old certificate after reload")
			}
			request(conn)
			r.Close()
			probe, err := net.Listen("tcp4", destination)
			if err != nil {
				t.Fatal("listener leaked", err)
			}
			probe.Close()
		})
	}
}
