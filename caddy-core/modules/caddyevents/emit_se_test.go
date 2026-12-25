package caddyevents

import (
	"context"
	"errors"
	"io"
	"testing"

	"github.com/caddyserver/caddy/v2"
	"go.uber.org/zap"
	"go.uber.org/zap/zapcore"
	"go.uber.org/zap/zaptest/observer"
)

type eventCallback func(context.Context, caddy.Event) error

func (fn eventCallback) Handle(ctx context.Context, e caddy.Event) error {
	return fn(ctx, e)
}
func eventFixture(log *zap.Logger) *App {
	return &App{logger: log, subscriptions: make(map[string]map[caddy.ModuleID][]Handler)}
}

func TestSEEventUnobserved(t *testing.T) {
	ctx := caddy.Context{Context: context.Background()}
	app := eventFixture(zap.NewNop())
	e := app.Emit(ctx, "TLS_Test", map[string]any{"n": 1})
	if e.Name() != "tls_test" || e.Data["n"] != 1 || e.Timestamp().IsZero() || e.Aborted != nil || e.ID() == ([16]byte{}) {
		t.Fatal("missing event fields")
	}
	if e.ID() == app.Emit(ctx, "TLS_Test", nil).ID() {
		t.Fatal("reused event ID")
	}
}

func TestSEEventReplacer(t *testing.T) {
	r := caddy.NewReplacer()
	ctx := caddy.Context{Context: context.WithValue(context.Background(), caddy.ReplacerCtxKey, r)}
	e := eventFixture(zap.NewNop()).Emit(ctx, "sample", map[string]any{"key": "value"})
	for k, want := range map[string]any{"event.id": e.ID(), "event.name": "sample", "event.data.key": "value"} {
		if got, ok := r.Get(k); !ok || got != want {
			t.Fatal(k, got)
		}
	}
}
func TestSEEventDispatch(t *testing.T) {
	for _, name := range []string{"", "handshake"} {
		t.Run("subscription_"+name, func(t *testing.T) {
			app := eventFixture(zap.NewNop())
			calls := 0
			if err := app.On(name, eventCallback(func(ctx context.Context, e caddy.Event) error {
				calls++
				r := ctx.Value(caddy.ReplacerCtxKey).(*caddy.Replacer)
				if n, ok := r.Get("event.name"); !ok || n != "handshake" {
					t.Fatal(n)
				}
				e.Data["handled"] = true
				return caddy.ErrEventAborted
			})); err != nil {
				t.Fatal(err)
			}
			got := app.Emit(caddy.Context{Context: context.Background()}, "handshake", map[string]any{})
			if calls != 1 || got.Data["handled"] != true || !errors.Is(got.Aborted, caddy.ErrEventAborted) {
				t.Fatal(calls, got)
			}
			ctx, cancel := context.WithCancel(context.Background())
			cancel()
			app.Emit(caddy.Context{Context: ctx}, "handshake", map[string]any{})
			if calls != 1 {
				t.Error("handler ran after cancellation")
			}
		})
	}
}
func TestSEEventDebug(t *testing.T) {
	core, logs := observer.New(zap.DebugLevel)
	e := eventFixture(zap.New(core)).Emit(caddy.Context{Context: context.Background()}, "sample", map[string]any{"n": 7})
	records := logs.FilterMessage("event").All()
	if len(records) != 1 {
		t.Fatal(len(records))
	}
	fields := records[0].ContextMap()
	if fields["name"] != "sample" || fields["id"] != e.ID().String() || fields["data"] == nil {
		t.Fatal(fields)
	}
}

func BenchmarkSEEvent(b *testing.B) {
	ctx := caddy.Context{Context: context.Background()}
	logger := zap.New(zapcore.NewCore(zapcore.NewJSONEncoder(zap.NewProductionEncoderConfig()), zapcore.AddSync(io.Discard), zap.InfoLevel))
	app := eventFixture(logger)
	data := map[string]any{"client_hello": "fixture"}
	b.ReportAllocs()
	for b.Loop() {
		app.Emit(ctx, "tls_get_certificate", data)
	}
}
