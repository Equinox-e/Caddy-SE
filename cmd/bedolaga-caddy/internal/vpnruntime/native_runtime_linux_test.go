//go:build linux

package vpnruntime

import (
	"encoding/json"
	"strings"
	"testing"
	"time"
)

func TestNativeEligibilityAcceptsLiteralSNIHandoff(t *testing.T) {
	data := []byte(`{"admin":{"disabled":true},"logging":{"logs":{"default":{"level":"ERROR"}}},"apps":{"layer4":{"servers":{"vpn":{"listen":[":18443"],"routes":[{"match":[{"tls":{"sni":["vpn.test"]}}],"handle":[{"handler":"proxy","upstreams":[{"dial":["127.0.0.1:10443"]}],"fd_handoff_socket":"/tmp/private/10443.sock"}]},{"handle":[{"handler":"close"}]}]}}}}}`)
	plan, ok := nativeEligibility(data, "/tmp/private")
	if !ok || plan.listen != ":18443" || len(plan.routes) != 1 || plan.routes[0].host != "vpn.test" || plan.routes[0].port != 10443 {
		t.Fatalf("unexpected native plan: %#v, eligible=%v", plan, ok)
	}
}

func TestNativeMatchingTimeout(t *testing.T) {
	for _, tc := range []struct {
		name, raw string
		want      time.Duration
		eligible  bool
	}{
		{"omitted", "", 3 * time.Second, true},
		{"numeric", "150000000", 150 * time.Millisecond, true},
		{"string", `"750ms"`, 750 * time.Millisecond, true},
		{"caddy-day-unit", `"1d"`, 24 * time.Hour, true},
		{"zero", "0", 3 * time.Second, true},
		{"negative", `"-1s"`, 3 * time.Second, true},
		{"nanosecond", "1", time.Nanosecond, true},
		{"maximum", "9223372036854775807", time.Duration(1<<63 - 1), true},
		{"overflow", "9223372036854775808", 0, false},
		{"fractional-number", "1.5", 0, false},
		{"boolean", "true", 0, false},
		{"invalid-string", `"forever"`, 0, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			root, server := nativeTestConfig(t)
			if tc.raw != "" {
				var value any
				d := json.NewDecoder(strings.NewReader(tc.raw))
				d.UseNumber()
				if err := d.Decode(&value); err != nil {
					t.Fatal(err)
				}
				server["matching_timeout"] = value
			}
			data, err := json.Marshal(root)
			if err != nil {
				t.Fatal(err)
			}
			plan, ok := nativeEligibility(data, "/tmp/private")
			if ok != tc.eligible || ok && plan.matchingTimeout != tc.want {
				t.Fatalf("eligible=%v timeout=%v; want %v %v", ok, plan.matchingTimeout, tc.eligible, tc.want)
			}
		})
	}
}

func nativeTestConfig(t *testing.T) (map[string]any, map[string]any) {
	t.Helper()
	root, err := decode([]byte(`{"admin":{"disabled":true},"logging":{"logs":{"default":{"level":"ERROR"}}},"apps":{"layer4":{"servers":{"vpn":{"listen":[":18443"],"routes":[{"match":[{"tls":{"sni":["vpn.test"]}}],"handle":[{"handler":"proxy","upstreams":[{"dial":["127.0.0.1:10443"]}],"fd_handoff_socket":"/tmp/private/10443.sock"}]},{"handle":[{"handler":"close"}]}]}}}}}`))
	if err != nil {
		t.Fatal(err)
	}
	server := object(object(object(object(root["apps"])["layer4"])["servers"])["vpn"])
	return root, server
}

func TestNativeCatchAllPreservesTerminalOrder(t *testing.T) {
	for _, mutation := range []string{"first", "middle", "extra-route-key", "extra-handler-key"} {
		t.Run(mutation, func(t *testing.T) {
			root, server := nativeTestConfig(t)
			routes := array(server["routes"])
			switch mutation {
			case "first":
				server["routes"] = []any{routes[1], routes[0]}
			case "middle":
				server["routes"] = []any{routes[0], routes[1], routes[0]}
			case "extra-route-key":
				object(routes[1])["group"] = "unsupported"
			case "extra-handler-key":
				object(array(object(routes[1])["handle"])[0])["extra"] = true
			}
			data, err := json.Marshal(root)
			if err != nil {
				t.Fatal(err)
			}
			if _, ok := nativeEligibility(data, "/tmp/private"); ok {
				t.Fatal("unsupported terminal route must retain Go handling")
			}
		})
	}
}

func TestNativeEligibilityRejectsNonLiteralRoutes(t *testing.T) {
	data := []byte(`{"admin":{"disabled":true},"logging":{"logs":{"default":{"level":"ERROR"}}},"apps":{"layer4":{"servers":{"vpn":{"listen":[":18443"],"routes":[{"match":[{"tls":{"sni":["*.vpn.test"]}}],"handle":[{"handler":"proxy","upstreams":[{"dial":["127.0.0.1:10443"]}],"fd_handoff_socket":"/tmp/private/10443.sock"}]}]}}}}}`)
	if _, ok := nativeEligibility(data, "/tmp/private"); ok {
		t.Fatal("wildcard SNI must stay on the Go frontend")
	}
}
