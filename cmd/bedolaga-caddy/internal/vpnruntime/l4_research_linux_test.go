//go:build linux && native_http_research

package vpnruntime

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestNativeL4ResearchKeepsControlAndBackendPlan(t *testing.T) {
	dir, err := os.MkdirTemp("/tmp", "l4-r85-")
	if err != nil {
		t.Fatal(err)
	}
	defer os.RemoveAll(dir)
	front := []byte(`{"admin":{"listen":"127.0.0.1:24191"},"apps":{"http":{"servers":{"probe":{"listen":["127.0.0.1:24192"],"routes":[{"handle":[{"handler":"static_response","body":"ordinary-control-http"}]}]}}},"layer4":{"servers":{"vpn":{"listen":[":24143"],"routes":[{"match":[{"tls":{"sni":["vpn.invalid"]}}],"handle":[{"handler":"proxy","proxy_protocol":"v2","upstreams":[{"dial":["127.0.0.1:24144"]}]}]},{"handle":[{"handler":"close"}]}]},"fallback":{"listen":[":24145"],"routes":[]}}}}}`)
	backend := []byte(`{"inbounds":[{"listen":"127.0.0.1","port":24144,"protocol":"vless","settings":{"decryption":"none"},"streamSettings":{"network":"tcp","sockopt":{"acceptProxyProtocol":true}}}],"outbounds":[{"protocol":"freedom"}]}`)
	plan, err := Prepare(front, backend, dir)
	if err != nil {
		t.Fatal(err)
	}
	before := bytes.Clone(plan.Caddy)
	residual, l4, err := compileNativeL4(plan.Caddy, dir)
	if err != nil || len(l4) != 1 || l4[0].name != "vpn" || len(l4[0].plan.routes) != 1 || l4[0].plan.routes[0].target != "" {
		t.Fatal(err, l4)
	}
	if !bytes.Equal(before, plan.Caddy) {
		t.Fatal("input mutated")
	}
	root, _ := decode(residual)
	if object(root["admin"])["listen"] != "127.0.0.1:24191" || object(object(root["apps"])["http"]) == nil || len(object(object(object(root["apps"])["layer4"])["servers"])) != 1 {
		t.Fatal("control or fallback changed")
	}
	state := &nativeHTTPRuntime{savedL4: savedNativeServers(plan.Caddy, "layer4", []string{"vpn"}), hash: sha256.Sum256(residual)}
	source := filepath.Join(dir, "source.json")
	if err := os.WriteFile(source, backend, 0600); err != nil {
		t.Fatal(err)
	}
	reload := newReloadTransform(backend, plan.Xray, plan.Ports, dir, source)
	for _, input := range [][]byte{plan.Caddy, front} {
		prepared, err := reload(input)
		if err != nil {
			t.Fatal("managed backend changed", err)
		}
		filtered, commit, err := state.PlanReload(prepared)
		if controllerOnly {
			if err == nil || commit != nil {
				t.Fatal("controller accepted unsupported residual", err)
			}
		} else if err != nil || commit != nil || !bytes.Equal(filtered, residual) {
			t.Fatal("stable reload differs", err)
		}
	}
	if _, _, err := state.PlanReload(residual); err == nil {
		t.Fatal("removed native L4 server accepted")
	}
	root, _ = decode(plan.Caddy)
	object(object(object(object(root["apps"])["layer4"])["servers"])["vpn"])["matching_timeout"] = "1s"
	changed, _ := json.Marshal(root)
	if _, _, err := state.PlanReload(changed); err == nil {
		t.Fatal("changed native route accepted")
	}
}

func TestNativeL4ResearchLeavesUnsupportedServerInGo(t *testing.T) {
	input := []byte(`{"admin":{"listen":"127.0.0.1:24191"},"apps":{"layer4":{"servers":{"vpn":{"listen":[":24143"],"routes":[{"match":[{"tls":{"sni":["*.invalid"]}}],"handle":[{"handler":"proxy","upstreams":[{"dial":["127.0.0.1:24144"]}]}]}]}}}}}`)
	output, servers, err := compileNativeL4(input, "/tmp/private")
	if err != nil || len(servers) != 0 || !bytes.Equal(input, output) {
		t.Fatal("unsupported SNI changed", err, servers)
	}
}

func TestExternalRelayKeepsUnsupportedServers(t *testing.T) {
	input := []byte(`{"apps":{"layer4":{"servers":{
		"relay":{"listen":[":443"],"routes":[
			{"match":[{"tls":{"sni":["vpn.example"]}}],"handle":[{"handler":"proxy","proxy_protocol":"v2","upstreams":[{"dial":["127.0.0.1:10444"]}]}]},
			{"match":[{"tls":{"sni":["web.example"]}}],"handle":[{"handler":"proxy","upstreams":[{"dial":["127.0.0.1:8443"]}]}]},
			{"handle":[{"handler":"close"}]}]},
		"legacy":{"listen":[":444"],"routes":[
			{"match":[{"tls":{"sni":["legacy.example"]}}],"handle":[{"handler":"proxy","proxy_protocol":"v1","upstreams":[{"dial":["127.0.0.1:10444"]}]}]}]}
	}}}}`)
	residual, servers, err := compileNativeL4For(input, "", true)
	if err != nil || len(servers) != 1 || servers[0].name != "relay" {
		t.Fatalf("compile result servers=%+v err=%v", servers, err)
	}
	routes := servers[0].plan.routes
	if len(routes) != 2 || !routes[0].proxyV2 || routes[0].target != "127.0.0.1" || routes[0].port != 10444 ||
		routes[1].proxyV2 || routes[1].port != 8443 {
		t.Fatalf("compiled routes = %+v", routes)
	}
	if got := savedNativeServers(residual, "layer4", []string{"legacy", "relay"}); got["legacy"] == nil || got["relay"] != nil {
		t.Fatalf("residual layer4 = %+v", got)
	}
	_, managed, err := compileNativeL4(input, "")
	if err != nil || len(managed) != 0 {
		t.Fatalf("managed compile consumed unprepared PROXY routes: %+v %v", managed, err)
	}
}

func TestNativeExternalUnixRelay(t *testing.T) {
	cases := []struct {
		name, dial string
		proxy      string
		eligible   bool
	}{
		{"absolute stream", "unix//run/xray/vpn.sock", "v2", true},
		{"no proxy header", "unix//run/xray/vpn.sock", "", false},
		{"proxy v1", "unix//run/xray/vpn.sock", "v1", false},
		{"abstract", "unix/@vx", "v2", false},
		{"relative", "unix/run/xray/vpn.sock", "v2", false},
		{"datagram", "unixgram//run/xray/vpn.sock", "v2", false},
		{"invalid separator", "unix//run/xray\tvpn.sock", "v2", false},
		{"path too long", "unix//" + strings.Repeat("x", 107), "v2", false},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			handler := map[string]any{
				"handler": "proxy", "upstreams": []any{map[string]any{"dial": []string{c.dial}}},
			}
			if c.proxy != "" {
				handler["proxy_protocol"] = c.proxy
			}
			server := map[string]any{
				"listen": []string{":443"},
				"routes": []any{map[string]any{
					"match":  []any{map[string]any{"tls": map[string]any{"sni": []string{"vpn.example"}}}},
					"handle": []any{handler},
				}},
			}
			input, err := json.Marshal(map[string]any{
				"apps": map[string]any{"layer4": map[string]any{"servers": map[string]any{"vpn": server}}},
			})
			if err != nil {
				t.Fatal(err)
			}
			residual, servers, err := compileNativeL4For(input, "", true)
			wantLen := 0
			if c.eligible {
				wantLen = 1
			}
			if err != nil || len(servers) != wantLen {
				t.Fatalf("servers=%+v err=%v", servers, err)
			}
			if !c.eligible {
				if !bytes.Equal(residual, input) {
					t.Fatal("unsupported Unix route changed")
				}
				return
			}
			route := servers[0].plan.routes[0]
			if !route.unix || !route.proxyV2 || route.target != "/run/xray/vpn.sock" || route.host != "vpn.example" {
				t.Fatalf("route=%+v", route)
			}
			if _, managed, err := compileNativeL4(input, ""); err != nil || len(managed) != 0 {
				t.Fatalf("managed compile unexpectedly selected external Unix route: %+v %v", managed, err)
			}
		})
	}
}
