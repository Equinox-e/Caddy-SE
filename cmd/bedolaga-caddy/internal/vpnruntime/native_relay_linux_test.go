//go:build linux

package vpnruntime

import (
	"encoding/json"
	"testing"
)

func TestNativeDefaultLogging(t *testing.T) {
	for _, tc := range []struct {
		name    string
		logging any
		want    int
	}{
		{"omitted", nil, 1}, {"empty", map[string]any{}, 1},
		{"info", map[string]any{"logs": map[string]any{"default": map[string]any{"level": "INFO"}}}, 1},
		{"warn", map[string]any{"logs": map[string]any{"default": map[string]any{"level": "WARN"}}}, 2},
		{"error", map[string]any{"logs": map[string]any{"default": map[string]any{"level": "ERROR"}}}, 3},
		{"scalar", "ignored", 0}, {"scalar-logs", map[string]any{"logs": "ignored"}, 0},
		{"null-default", map[string]any{"logs": map[string]any{"default": nil}}, 0},
		{"numeric-level", map[string]any{"logs": map[string]any{"default": map[string]any{"level": 42}}}, 0},
		{"debug", map[string]any{"logs": map[string]any{"default": map[string]any{"level": "DEBUG"}}}, 0},
		{"custom-writer", map[string]any{"logs": map[string]any{"default": map[string]any{"writer": map[string]any{"output": "file"}}}}, 0},
	} {
		t.Run(tc.name, func(t *testing.T) {
			root, _ := nativeTestConfig(t)
			delete(root, "logging")
			if tc.logging != nil {
				root["logging"] = tc.logging
			}
			data, err := json.Marshal(root)
			if err != nil {
				t.Fatal(err)
			}
			plan, ok := nativeEligibility(data, "/tmp/private")
			if ok != (tc.want != 0) || ok && plan.logLevel != tc.want {
				t.Fatalf("eligible=%v level=%d; want %d", ok, plan.logLevel, tc.want)
			}
		})
	}
}

func TestNativeAuxiliaryRelayEligibility(t *testing.T) {
	for _, tc := range []struct{ dial, target string }{
		{"127.0.0.1:10443", "127.0.0.1"}, {"127.2.3.4:10443", "127.2.3.4"},
		{"[::1]:10443", "::1"}, {"[::ffff:127.0.0.1]:10443", "127.0.0.1"},
		{"localhost:10443", ""}, {"192.0.2.1:10443", ""}, {"[::2]:10443", ""},
		{"127.0.0.1:0", ""}, {"127.0.0.1:65536", ""},
	} {
		t.Run(tc.dial, func(t *testing.T) {
			root, server := nativeTestConfig(t)
			h := object(array(object(array(server["routes"])[0])["handle"])[0])
			delete(h, "fd_handoff_socket")
			h["upstreams"] = []any{map[string]any{"dial": []any{tc.dial}}}
			data, err := json.Marshal(root)
			if err != nil {
				t.Fatal(err)
			}
			plan, ok := nativeEligibility(data, "/tmp/private")
			if ok != (tc.target != "") || ok && plan.routes[0].target != tc.target {
				t.Fatalf("plan=%#v eligible=%v; want target %q", plan, ok, tc.target)
			}
		})
	}
	for _, handoff := range []bool{false, true} {
		root, server := nativeTestConfig(t)
		h := object(array(object(array(server["routes"])[0])["handle"])[0])
		if !handoff {
			delete(h, "fd_handoff_socket")
		}
		object(array(h["upstreams"])[0])["max_connections"] = 1
		data, _ := json.Marshal(root)
		if _, ok := nativeEligibility(data, "/tmp/private"); ok {
			t.Fatal("upstream controls must retain Go implementation")
		}
	}
}
