package layer4

import (
	"context"
	"encoding/json"
	"errors"
	"net"
	"sync"
	"testing"
	"time"

	"github.com/caddyserver/caddy/v2"
	"go.uber.org/zap"
)

type seRouteProbe struct {
	Action string `json:"action"`
}

var actionError = errors.New("route action failed")

func (*seRouteProbe) CaddyModule() caddy.ModuleInfo {
	return caddy.ModuleInfo{ID: "layer4.handlers.se_test_route", New: func() caddy.Module { return new(seRouteProbe) }}
}
func init() { caddy.RegisterModule(new(seRouteProbe)) }
func (p *seRouteProbe) Handle(c *Connection, next Handler) error {
	switch p.Action {
	case "stop":
		return nil
	case "err":
		return actionError
	case "swap":
		return next.Handle(c.Wrap(c.Conn))
	case "continue":
		return next.Handle(c)
	case "twice":
		if err := next.Handle(c); err != nil {
			return err
		}
		return next.Handle(c.Wrap(c.Conn))
	case "after":
		if err := next.Handle(c); err != nil {
			return err
		}
		return actionError
	default:
		panic("invalid test action")
	}
}
func seCompiledRoutes(t testing.TB, next Handler, groups ...[]string) Handler {
	t.Helper()
	ctx, cancel := caddy.NewContext(caddy.Context{Context: context.Background()})
	t.Cleanup(cancel)
	var rs RouteList
	for _, actions := range groups {
		r := new(Route)
		for _, act := range actions {
			raw, err := json.Marshal(map[string]string{"handler": "se_test_route", "action": act})
			if err != nil {
				t.Fatal(err)
			}
			r.HandlersRaw = append(r.HandlersRaw, raw)
		}
		rs = append(rs, r)
	}
	if err := rs.Provision(ctx); err != nil {
		t.Fatal(err)
	}
	return rs.Compile(zap.NewNop(), time.Second, next)
}
func TestSERouteDispatch(t *testing.T) {
	for _, tc := range []struct {
		name     string
		groups   [][]string
		wantCall bool
		wantSwap bool
		wantErr  error
	}{
		{"empty", [][]string{{}}, true, false, nil},
		{"stop", [][]string{{"stop"}, {"err"}}, false, false, nil},
		{"early-error", [][]string{{"err"}}, false, false, actionError},
		{"pass", [][]string{{"continue"}}, true, false, nil},
		{"swap", [][]string{{"swap"}, {"continue"}}, true, true, nil},
		{"repeat", [][]string{{"twice"}}, true, true, nil},
		{"chain", [][]string{{"continue", "swap", "continue"}}, true, true, nil},
		{"chain-stop", [][]string{{"continue", "stop", "err"}, {"err"}}, false, false, nil},
		{"late-error", [][]string{{"after", "continue"}}, false, false, actionError},
	} {
		t.Run(tc.name, func(t *testing.T) {
			l, r := net.Pipe()
			defer l.Close()
			defer r.Close()
			input := WrapConnection(l, nil, zap.NewNop())
			var got *Connection
			calls := 0
			next := HandlerFunc(func(c *Connection) error { calls++; got = c; return nil })
			if err := seCompiledRoutes(t, next, tc.groups...).Handle(input); !errors.Is(err, tc.wantErr) {
				t.Fatal(err)
			}
			if calls > 1 || (calls == 1) != tc.wantCall || (got != nil && (got != input) != tc.wantSwap) {
				t.Fatalf("calls=%d wrapped=%t", calls, got != input)
			}
		})
	}
}
func TestSERouteDispatchConcurrent(t *testing.T) {
	var seen sync.Map
	next := HandlerFunc(func(c *Connection) error {
		if _, ok := seen.LoadAndDelete(c.Conn); !ok {
			t.Error("wrong continuation")
		}
		return nil
	})
	routed := seCompiledRoutes(t, next, []string{"continue", "swap"}, []string{"continue"})
	var wg sync.WaitGroup
	for i := 0; i < 64; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			l, r := net.Pipe()
			defer l.Close()
			defer r.Close()
			seen.Store(l, true)
			if err := routed.Handle(WrapConnection(l, nil, zap.NewNop())); err != nil {
				t.Error(err)
			}
		}()
	}
	wg.Wait()
	seen.Range(func(k, v any) bool { t.Error("missed continuation"); return false })
}

type seNoTimer struct{ net.Conn }

func (seNoTimer) SetReadDeadline(time.Time) error { return nil }
func BenchmarkSERouteDispatch(b *testing.B) {
	for _, tc := range []struct {
		name    string
		actions []string
	}{
		{"terminal", []string{"stop"}},
		{"chain", []string{"continue", "continue", "stop"}},
	} {
		b.Run(tc.name, func(b *testing.B) {
			h := seCompiledRoutes(b, nopHandler{}, tc.actions)
			l, r := net.Pipe()
			defer l.Close()
			defer r.Close()
			cx := WrapConnection(seNoTimer{l}, nil, zap.NewNop())
			b.ReportAllocs()
			b.ResetTimer()
			for i := 0; i < b.N; i++ {
				if err := h.Handle(cx); err != nil {
					b.Fatal(err)
				}
			}
		})
	}
}
