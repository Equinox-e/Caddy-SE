//go:build linux

package vpnruntime

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/caddyserver/caddy/v2"
)

type nativeRoute struct {
	port    int
	host    string
	target  string // Empty means managed descriptor handoff.
	proxyV2 bool
	unix    bool
}
type nativePlan struct {
	listen          string
	routes          []nativeRoute
	matchingTimeout time.Duration
	logLevel        int
}

func keysOnly(m map[string]any, keys ...string) bool {
	allowed := map[string]bool{}
	for _, k := range keys {
		allowed[k] = true
	}
	for k := range m {
		if !allowed[k] {
			return false
		}
	}
	return true
}
func nativeOptionalObject(raw any) (map[string]any, bool) {
	if raw == nil {
		return nil, true
	}
	m, ok := raw.(map[string]any)
	return m, ok
}
func nativeLiteralHost(host string) bool {
	if host == "" || len(host) > 255 || strings.HasSuffix(host, ".") {
		return false
	}
	for _, c := range strings.ToLower(host) {
		if !((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '.' || c == '-' || c == '_') {
			return false
		}
	}
	return true
}

// Unsupported configurations retain the complete existing Go implementation.
// Fixed literal-SNI routes may hand off managed descriptors or relay raw TCP
// to a literal loopback address; HTTP, admin and other features stay in Go.
func nativeEligibility(data []byte, dir string) (nativePlan, bool) {
	return nativeEligibilityFor(data, dir, false)
}

func nativeEligibilityFor(data []byte, dir string, externalRelay bool) (nativePlan, bool) {
	p := nativePlan{matchingTimeout: 3 * time.Second, logLevel: 1}
	root, err := decode(data)
	if err != nil || !keysOnly(root, "admin", "logging", "apps") {
		return p, false
	}
	admin := object(root["admin"])
	if admin["disabled"] != true || !keysOnly(admin, "disabled") {
		return p, false
	}
	// Only the default stderr JSON logger is implemented natively. Reject
	// malformed values as well as unsupported customization before exec.
	logging, valid := nativeOptionalObject(root["logging"])
	if !valid || !keysOnly(logging, "logs") {
		return p, false
	}
	logs, valid := nativeOptionalObject(logging["logs"])
	if !valid {
		return p, false
	}
	if len(logs) > 0 {
		if len(logs) != 1 {
			return p, false
		}
		raw, exists := logs["default"]
		log, valid := raw.(map[string]any)
		if !exists || !valid || !keysOnly(log, "level") {
			return p, false
		}
		level := ""
		if raw := log["level"]; raw != nil {
			var ok bool
			level, ok = raw.(string)
			if !ok {
				return p, false
			}
		}
		switch strings.ToUpper(level) {
		case "", "INFO":
			p.logLevel = 1
		case "WARN":
			p.logLevel = 2
		case "ERROR":
			p.logLevel = 3
		default:
			return p, false
		}
	}
	apps := object(root["apps"])
	if len(apps) != 1 {
		return p, false
	}
	l4 := object(apps["layer4"])
	if !keysOnly(l4, "servers") {
		return p, false
	}
	servers := object(l4["servers"])
	if len(servers) != 1 {
		return p, false
	}
	for _, value := range servers {
		server := object(value)
		if !keysOnly(server, "listen", "routes", "matching_timeout") {
			return p, false
		}
		if raw, exists := server["matching_timeout"]; exists {
			encoded, err := json.Marshal(raw)
			var duration caddy.Duration
			if err != nil || json.Unmarshal(encoded, &duration) != nil {
				return p, false
			}
			// Match layer4.Server.Provision, including nonpositive defaults.
			if duration > 0 {
				p.matchingTimeout = time.Duration(duration)
			}
		}
		listen := array(server["listen"])
		if len(listen) != 1 {
			return p, false
		}
		p.listen = text(listen[0])
		if _, _, err := net.SplitHostPort(p.listen); err != nil {
			return p, false
		}
		routes := array(server["routes"])
		for index, value := range routes {
			route := object(value)
			if _, hasMatch := route["match"]; !hasMatch {
				handles := array(route["handle"])
				// A catch-all close is terminal. Skipping one in the middle would
				// incorrectly make subsequent SNI routes reachable.
				if index != len(routes)-1 || !keysOnly(route, "handle") || len(handles) != 1 ||
					text(object(handles[0])["handler"]) != "close" || !keysOnly(object(handles[0]), "handler") {
					return p, false
				}
				continue
			}
			if !keysOnly(route, "match", "handle") {
				return p, false
			}
			matches := array(route["match"])
			handles := array(route["handle"])
			if len(matches) != 1 || len(handles) != 1 {
				return p, false
			}
			match := object(matches[0])
			if len(match) != 1 {
				return p, false
			}
			tls := object(match["tls"])
			if !keysOnly(tls, "sni") {
				return p, false
			}
			names := array(tls["sni"])
			if len(names) == 0 {
				return p, false
			}
			h := object(handles[0])
			if text(h["handler"]) != "proxy" || !keysOnly(h, "handler", "upstreams", "fd_handoff_socket", "proxy_protocol") {
				return p, false
			}
			proxyV2 := false
			if protocol, exists := h["proxy_protocol"]; exists {
				if !externalRelay || protocol != "v2" {
					return p, false
				}
				proxyV2 = true
			}
			upstreams := array(h["upstreams"])
			if len(upstreams) != 1 || !keysOnly(object(upstreams[0]), "dial") {
				return p, false
			}
			dials := array(object(upstreams[0])["dial"])
			if len(dials) != 1 {
				return p, false
			}
			compiled, ok := nativeRouteForDial(text(dials[0]), h, dir, externalRelay, proxyV2)
			if !ok {
				return p, false
			}
			for _, name := range names {
				host := text(name)
				if !nativeLiteralHost(host) || len(p.routes) == 128 {
					return p, false
				}
				compiled.host = strings.ToLower(host)
				p.routes = append(p.routes, compiled)
			}
		}
	}
	return p, len(p.routes) > 0
}

// Unix stream upstreams use ordinary filesystem permissions and carry the
// original TCP address via PROXY v2. The path must fit Linux sockaddr_un.
func nativeRouteForDial(dial string, handler map[string]any, dir string, externalRelay, proxyV2 bool) (nativeRoute, bool) {
	route := nativeRoute{proxyV2: proxyV2}
	handoffSocket, handoff := handler["fd_handoff_socket"]
	if path, unix := strings.CutPrefix(dial, "unix/"); unix {
		if !externalRelay || !proxyV2 || handoff || !filepath.IsAbs(path) || path == "/" ||
			len(path) >= 108 || filepath.Clean(path) != path || strings.ContainsAny(path, "\x00\t\r\n") {
			return route, false
		}
		route.target, route.unix = path, true
		return route, true
	}

	address, ps, err := net.SplitHostPort(dial)
	route.port = port(ps)
	if err != nil || route.port == 0 || !loopback(address) {
		return route, false
	}
	if handoff {
		return route, !externalRelay && text(handoffSocket) == filepath.Join(dir, strconv.Itoa(route.port)+".sock")
	}
	ip := net.ParseIP(address)
	if ip == nil || !ip.IsLoopback() {
		return route, false
	}
	route.target = ip.String()
	return route, true
}

type nativeTerminalHTTPServer struct {
	network, listen string
	upstream        string
	port            int
	body            string
	contentType     byte
}

const maxTerminalHTTPServers = 8

var terminalHTTP func([]byte) ([]byte, []nativeTerminalHTTPServer, error)

func runNative(plan Plan, dir, xray, supervisor string, httpServers []nativeTerminalHTTPServer) (bool, error) {
	p, eligible := nativeEligibility(plan.Caddy, dir)
	if !eligible {
		return false, nil
	}
	exe, err := os.Executable()
	if err != nil {
		return true, err
	}
	name := "native-router"
	switch len(httpServers) {
	case 0:
	case 1:
		name = "native-router-static"
		if httpServers[0].upstream != "" {
			name = "native-router-proxy"
		}
	default:
		name = "native-router-http"
	}
	router := filepath.Join(filepath.Dir(exe), name)
	st, err := os.Stat(router)
	if os.IsNotExist(err) {
		return false, nil
	}
	if err != nil {
		return true, err
	}
	if !st.Mode().IsRegular() || st.Mode()&0111 == 0 {
		return true, fmt.Errorf("native router is not an executable regular file")
	}
	var httpWorker string
	if len(httpServers) != 0 {
		httpWorker = filepath.Join(filepath.Dir(exe), "native-http")
		workerInfo, statErr := os.Stat(httpWorker)
		if os.IsNotExist(statErr) {
			return false, nil
		}
		if statErr != nil {
			return true, statErr
		}
		if !workerInfo.Mode().IsRegular() || workerInfo.Mode()&0111 == 0 {
			return true, fmt.Errorf("native HTTP worker is not an executable regular file")
		}
	}
	xray, err = filepath.Abs(xray)
	if err != nil {
		return true, err
	}
	supervisor, err = filepath.Abs(supervisor)
	if err != nil {
		return true, err
	}
	// Descriptor matching peeks at an unread TCP stream. Linux MPTCP can
	// return only the first queued fragment for repeated MSG_PEEK calls;
	// do not inherit a toolchain-dependent MPTCP default into this profile.
	lc := net.ListenConfig{}
	lc.SetMultipathTCP(false)
	listener, err := lc.Listen(context.Background(), "tcp", p.listen)
	if err != nil {
		return true, err
	}
	defer listener.Close()
	tcp, ok := listener.(*net.TCPListener)
	if !ok {
		return true, fmt.Errorf("native listener is not TCP")
	}
	file, err := tcp.File()
	if err != nil {
		return true, err
	}
	defer file.Close()
	var text strings.Builder
	fmt.Fprintf(&text, "BDFR3 %d %d %d\n", os.Getpid(), p.matchingTimeout.Nanoseconds(), p.logLevel)
	for _, r := range p.routes {
		if r.target == "" {
			fmt.Fprintf(&text, "H\t%d\t%s\n", r.port, r.host)
		} else {
			fmt.Fprintf(&text, "T\t%d\t%s\t%s\n", r.port, r.host, r.target)
		}
	}
	routeFile := filepath.Join(dir, "front.routes")
	if err := os.WriteFile(routeFile, []byte(text.String()), 0600); err != nil {
		return true, err
	}
	ports := make([]string, len(plan.Ports))
	for i, p := range plan.Ports {
		ports[i] = strconv.Itoa(p)
	}
	backend := filepath.Join(dir, "xray.json")
	files := []*os.File{file}
	args := []string{router, strconv.Itoa(int(file.Fd())), routeFile, dir, strings.Join(ports, ",")}
	for _, http := range httpServers {
		httpListener, err := lc.Listen(context.Background(), http.network, http.listen)
		if err != nil {
			return true, fmt.Errorf("terminal HTTP listener: %w", err)
		}
		defer httpListener.Close()
		httpFile, err := httpListener.(*net.TCPListener).File()
		if err != nil {
			return true, err
		}
		defer httpFile.Close()

		files = append(files, httpFile)
		listenerFD := strconv.Itoa(int(httpFile.Fd()))
		if http.upstream != "" {
			args = append(args, "--http-proxy", listenerFD, http.upstream, strconv.Itoa(http.port), httpWorker)
		} else {
			body, err := os.CreateTemp(dir, "http-body-")
			if err != nil {
				return true, err
			}
			defer body.Close()
			if err := os.Remove(body.Name()); err != nil {
				return true, err
			}
			if _, err := body.Write(append([]byte{http.contentType}, http.body...)); err != nil {
				return true, err
			}
			if _, err := body.Seek(0, 0); err != nil {
				return true, err
			}
			files = append(files, body)
			args = append(args, "--http-static", listenerFD, strconv.Itoa(int(body.Fd())), httpWorker)
		}
	}
	if len(httpServers) != 0 {
		if err := os.WriteFile(backend, plan.Xray, 0600); err != nil {
			return true, err
		}
	}
	// Only the prepared socket and optional HTTP descriptors survive exec.
	for _, f := range files {
		if _, _, errno := syscall.Syscall(syscall.SYS_FCNTL, f.Fd(), syscall.F_SETFD, 0); errno != 0 {
			return true, errno
		}
	}
	args = append(args, supervisor, xray, "run", "-config", backend)
	return true, syscall.Exec(router, args, os.Environ())
}
