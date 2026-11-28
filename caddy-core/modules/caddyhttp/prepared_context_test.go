package caddyhttp

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/caddyserver/caddy/v2"
)

func TestPreparedContextPreservesParentAndOverrides(t *testing.T) {
	type externalKey struct{}
	parent, cancel := context.WithDeadline(context.WithValue(context.Background(), externalKey{}, "parent"), time.Now().Add(time.Hour))
	defer cancel()
	parent = context.WithValue(parent, caddy.ReplacerCtxKey, "old")
	r := httptest.NewRequest(http.MethodGet, "http://example.test/path?q=1", nil).WithContext(parent)
	repl := caddy.NewReplacer()
	prepared := PrepareRequest(r, repl, httptest.NewRecorder(), nil)
	ctx := prepared.Context()
	if ctx.Value(externalKey{}) != "parent" || ctx.Value(caddy.ReplacerCtxKey) != repl {
		t.Fatal("parent value or replacement shadowing changed")
	}
	if server, ok := ctx.Value(ServerCtxKey).(*Server); !ok || server != nil {
		t.Fatal("typed nil server changed")
	}
	if d, ok := ctx.Deadline(); !ok || d.IsZero() || ctx.Done() != parent.Done() {
		t.Fatal("parent deadline/cancellation channel changed")
	}
	vars := ctx.Value(VarsCtxKey).(map[string]any)
	vars["custom"] = 42
	if ctx.Value(VarsCtxKey).(map[string]any)["custom"] != 42 {
		t.Fatal("mutable request variables were copied")
	}
	ctx.Value(routeGroupCtxKey).(map[string]struct{})["group"] = struct{}{}
	if ctx.Value(ExtraLogFieldsCtxKey) != ctx.Value(ExtraLogFieldsCtxKey) {
		t.Fatal("extra log fields identity changed")
	}
	original := ctx.Value(OriginalRequestCtxKey).(http.Request)
	prepared.URL.Path = "/modified"
	if original.URL.Path != "/path" || original.URL.RawQuery != "q=1" {
		t.Fatal("original URL was not isolated")
	}
	if context.WithValue(ctx, VarsCtxKey, "override").Value(VarsCtxKey) != "override" {
		t.Fatal("subsequent middleware cannot override a key")
	}
	cancel()
	if ctx.Err() != context.Canceled {
		t.Fatal("parent cancellation was lost")
	}
	child, stop := context.WithCancel(ctx)
	defer stop()
	if child.Err() != context.Canceled {
		t.Fatal("child cancellation propagation was lost")
	}
}

func BenchmarkPrepareRequestContext(b *testing.B) {
	r := httptest.NewRequest(http.MethodGet, "http://example.test/path", nil)
	w := httptest.NewRecorder()
	b.ReportAllocs()
	for b.Loop() {
		PrepareRequest(r, caddy.NewReplacer(), w, nil)
	}
}
