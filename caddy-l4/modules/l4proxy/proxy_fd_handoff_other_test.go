//go:build !linux

package l4proxy

import (
	"context"
	"testing"

	"github.com/caddyserver/caddy/v2"
)

func TestFDHandoffUnsupportedPlatform(t *testing.T) {
	h := &Handler{FDHandoffSocket: "/private/handoff.sock"}
	ctx, cancel := caddy.NewContext(caddy.Context{Context: context.Background()})
	defer cancel()
	if err := h.Provision(ctx); err == nil || err.Error() != "fd_handoff_socket requires Linux" {
		t.Fatalf("unexpected provisioning error: %v", err)
	}
	if err := h.handoffFD(nil); err == nil || err.Error() != "fd_handoff_socket requires Linux" {
		t.Fatalf("unexpected handoff error: %v", err)
	}
}
