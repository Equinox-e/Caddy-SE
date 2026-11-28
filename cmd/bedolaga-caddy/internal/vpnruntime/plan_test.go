package vpnruntime

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
)

func TestPrepareMixedListenersPreservesOrdinaryProxy(t *testing.T) {
	front := []byte(`{"apps":{"layer4":{"servers":{"vpn":{"routes":[{"handle":[{"handler":"proxy","proxy_protocol":"v2","upstreams":[{"dial":["127.0.0.1:10443"]}]}]},{"handle":[{"handler":"proxy","proxy_protocol":"v2","upstreams":[{"dial":["127.0.0.1:10444"]}]}]},{"handle":[{"handler":"tls"},{"handler":"proxy","proxy_protocol":"v2","upstreams":[{"dial":["127.0.0.1:10445"]}]}]}]}}}}}`)
	back := []byte(`{"inbounds":[{"listen":"127.0.0.1","port":10443,"protocol":"trojan","streamSettings":{"network":"tcp","sockopt":{"acceptProxyProtocol":true}}},{"listen":"::1","port":"10444","protocol":"vless","streamSettings":{"network":"xhttp","sockopt":{"acceptProxyProtocol":true}}},{"listen":"127.0.0.1","port":10445,"protocol":"vless","streamSettings":{"network":"raw","sockopt":{"acceptProxyProtocol":true}}}],"outbounds":[{"tag":"keep","settings":{"integer":9007199254740993}}]}`)
	beforeFront, beforeBack := bytes.Clone(front), bytes.Clone(back)
	p, err := Prepare(front, back, "/tmp/private")
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(front, beforeFront) || !bytes.Equal(back, beforeBack) {
		t.Fatal("source configurations mutated")
	}
	if len(p.Ports) != 2 || p.Ports[0] != 10443 || p.Ports[1] != 10444 {
		t.Fatal(p.Ports)
	}
	if strings.Count(string(p.Caddy), "fd_handoff_socket") != 2 || strings.Count(string(p.Caddy), "proxy_protocol") != 1 {
		t.Fatal("ordinary path changed")
	}
	if strings.Count(string(p.Xray), "acceptProxyProtocol") != 1 || !strings.Contains(string(p.Xray), "9007199254740993") {
		t.Fatal("unmanaged backend or integer changed")
	}
}

const testBackend = `{"inbounds":[{"listen":"127.0.0.1","port":10443,"protocol":"vless","settings":{"clients":[{"id":"unchanged-user"}]},"streamSettings":{"network":"raw","sockopt":{"acceptProxyProtocol":true,"tcpFastOpen":false}}}],"routing":{"rules":[{"type":"field","outboundTag":"direct"}]}}`
const testFrontend = `{"admin":{"disabled":true},"apps":{"layer4":{"servers":{"vpn":{"listen":[":18443"],"routes":[{"match":[{"tls":{"sni":["vpn.test"]}}],"handle":[{"handler":"subroute","routes":[{"handle":[{"handler":"proxy","proxy_protocol":"v2","upstreams":[{"dial":["127.0.0.1:10443"]}]}]}]}]}]}}}}}`

func TestPrepareUnixSocketPathBoundary(t *testing.T) {
	for _, directoryBytes := range []int{96, 97} {
		front, back := []byte(testFrontend), []byte(testBackend)
		beforeFront, beforeBack := bytes.Clone(front), bytes.Clone(back)
		plan, err := Prepare(front, back, "/"+strings.Repeat("d", directoryBytes-1))
		if directoryBytes == 96 {
			if err != nil || len(plan.Ports) != 1 {
				t.Fatalf("107-byte Unix socket path must be representable: %v", err)
			}
		} else if err == nil || !strings.Contains(err.Error(), "runtime directory too long") {
			t.Fatalf("108-byte Unix socket path must fail before startup: %v", err)
		}
		if !bytes.Equal(front, beforeFront) || !bytes.Equal(back, beforeBack) {
			t.Fatal("source configuration mutated")
		}
	}
}

func TestPreparePreservesClientsAndUnrelatedOptions(t *testing.T) {
	p, err := Prepare([]byte(testFrontend), []byte(testBackend), "/tmp/private")
	if err != nil {
		t.Fatal(err)
	}
	if len(p.Ports) != 1 || p.Ports[0] != 10443 {
		t.Fatal(p.Ports)
	}
	if !strings.Contains(string(p.Caddy), `"fd_handoff_socket":"/tmp/private/10443.sock"`) || strings.Contains(string(p.Caddy), `"proxy_protocol"`) {
		t.Fatal("frontend was not converted")
	}
	if strings.Contains(string(p.Xray), "acceptProxyProtocol") || !strings.Contains(string(p.Xray), "unchanged-user") || !strings.Contains(string(p.Xray), `"tcpFastOpen":false`) || !strings.Contains(string(p.Xray), `"outboundTag":"direct"`) {
		t.Fatal("backend settings lost")
	}
	if !strings.Contains(testFrontend, `"proxy_protocol":"v2"`) || !strings.Contains(testBackend, "acceptProxyProtocol") {
		t.Fatal("input changed")
	}
}

func TestPrepareDoesNotDisableProtocolOnSharedUnsafeRoute(t *testing.T) {
	front, err := decode([]byte(testFrontend))
	if err != nil {
		t.Fatal(err)
	}
	server := object(object(object(object(front["apps"])["layer4"])["servers"])["vpn"])
	server["routes"] = append(array(server["routes"]), map[string]any{"handle": []any{
		map[string]any{"handler": "tls"},
		map[string]any{"handler": "proxy", "proxy_protocol": "v2", "upstreams": []any{map[string]any{"dial": []any{"127.0.0.1:10443"}}}},
	}})
	data, _ := json.Marshal(front)
	if _, err := Prepare(data, []byte(testBackend), "/tmp/private"); err == nil {
		t.Fatal("shared listener was converted despite a consuming handler")
	}
}

func TestPrepareRejectsUnsupportedOrAmbiguousBackend(t *testing.T) {
	for _, tc := range []struct{ name, backend string }{
		{"public listen", strings.Replace(testBackend, "127.0.0.1", "0.0.0.0", 1)},
		{"UDP", strings.Replace(testBackend, `"network":"raw"`, `"network":"quic"`, 1)},
		{"API protocol", strings.Replace(testBackend, `"protocol":"vless"`, `"protocol":"dokodemo-door"`, 1)},
		{"trailing data", testBackend + " garbage"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := Prepare([]byte(testFrontend), []byte(tc.backend), "/tmp/private"); err == nil {
				t.Fatal("unsupported config accepted")
			}
		})
	}
	backend, _ := decode([]byte(testBackend))
	backend["inbounds"] = append(array(backend["inbounds"]), array(backend["inbounds"])[0])
	data, _ := json.Marshal(backend)
	if _, err := Prepare([]byte(testFrontend), data, "/tmp/private"); err == nil {
		t.Fatal("duplicate backend port accepted")
	}
}
