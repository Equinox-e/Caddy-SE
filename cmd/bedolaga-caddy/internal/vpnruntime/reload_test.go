package vpnruntime

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestReloadPreservesManagedPlanAndRejectsBackendChanges(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "xray.json")
	if err := os.WriteFile(file, []byte(testBackend), 0600); err != nil {
		t.Fatal(err)
	}
	plan, err := Prepare([]byte(testFrontend), []byte(testBackend), "/tmp/managed")
	if err != nil {
		t.Fatal(err)
	}
	transform := newReloadTransform([]byte(testBackend), plan.Xray, plan.Ports, "/tmp/managed", file)
	for _, input := range [][]byte{[]byte(testFrontend), plan.Caddy} {
		input = bytes.ReplaceAll(input, []byte("vpn.test"), []byte("new.test"))
		before := bytes.Clone(input)
		output, err := transform(input)
		if err != nil || !bytes.Contains(output, []byte("new.test")) || !bytes.Contains(output, []byte("fd_handoff_socket")) || bytes.Contains(output, []byte("proxy_protocol")) {
			t.Fatalf("safe original/runtime reload: %s, %v", output, err)
		}
		if !bytes.Equal(input, before) {
			t.Fatal("input mutated")
		}
	}
	for _, mutation := range []struct{ name, input string }{
		{"target port", strings.ReplaceAll(testFrontend, "10443", "10444")},
		{"private socket", strings.ReplaceAll(string(plan.Caddy), "/tmp/managed/", "/tmp/other/")},
		{"target/socket mismatch", strings.ReplaceAll(string(plan.Caddy), "127.0.0.1:10443", "127.0.0.1:10444")},
		{"double framing", strings.ReplaceAll(string(plan.Caddy), `"fd_handoff_socket":`, `"proxy_protocol":"v2","fd_handoff_socket":`)},
		{"removed route", `{"apps":{"layer4":{"servers":{}}}}`},
		{"unsafe sequence", strings.ReplaceAll(testFrontend, `"handler":"subroute"`, `"handler":"tls"`)},
	} {
		t.Run(mutation.name, func(t *testing.T) {
			if _, err := transform([]byte(mutation.input)); err == nil {
				t.Fatal("backend-incompatible reload accepted")
			}
		})
	}
	if err := os.WriteFile(file, []byte(testBackend+"\n"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := transform(plan.Caddy); err == nil {
		t.Fatal("changed backend source accepted")
	}
	if err := os.Remove(file); err != nil {
		t.Fatal(err)
	}
	if _, err := transform(plan.Caddy); err == nil {
		t.Fatal("missing backend source accepted")
	}
}
