//go:build linux

package layer4

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"testing"
	"time"

	"github.com/caddyserver/caddy/v2"
	"go.uber.org/zap"
)

type automaticPeekMatcher struct{}

func init() {
	caddy.RegisterModule(&automaticPeekMatcher{})
	caddy.RegisterModule(&automaticPeekHandler{})
}
func (*automaticPeekMatcher) CaddyModule() caddy.ModuleInfo {
	return caddy.ModuleInfo{ID: "layer4.matchers.test_auto_peek", New: func() caddy.Module { return new(automaticPeekMatcher) }}
}
func (*automaticPeekMatcher) Match(cx *Connection) (bool, error) {
	buf := make([]byte, 3)
	_, err := io.ReadFull(cx, buf)
	return string(buf) == "abc", err
}

type automaticPeekHandler struct {
	Preserve bool `json:"preserve"`
}

func (*automaticPeekHandler) CaddyModule() caddy.ModuleInfo {
	return caddy.ModuleInfo{ID: "layer4.handlers.test_auto_peek", New: func() caddy.Module { return new(automaticPeekHandler) }}
}
func (h *automaticPeekHandler) NeedsUnreadTCP() bool { return h.Preserve }
func (h *automaticPeekHandler) Handle(cx *Connection, _ Handler) error {
	var src io.Reader = cx
	if h.Preserve {
		if !cx.KernelPeekReady() {
			return fmt.Errorf("original queue not preserved")
		}
		if _, err := cx.TakeKernelPeek(); err != nil {
			return err
		}
		src = cx.Conn
	} else if cx.kernelPeekMode {
		return fmt.Errorf("ordinary route unexpectedly enabled peek")
	}
	body, err := io.ReadAll(src)
	if err != nil {
		return err
	}
	if string(body) != "abc" {
		return fmt.Errorf("lost or duplicated matching bytes: %q", body)
	}
	_, err = cx.Conn.Write([]byte("ok"))
	return err
}

func TestAutomaticPeekPreservesMatchedTCPWithoutEnvironment(t *testing.T) {
	for _, preserve := range []bool{false, true} {
		t.Run(fmt.Sprintf("preserve=%v", preserve), func(t *testing.T) {
			t.Setenv("CADDY_KERNEL_PEEK", "")
			ctx, cancel := caddy.NewContext(caddy.Context{Context: context.Background()})
			defer cancel()
			routes := RouteList{&Route{
				MatcherSetsRaw: []caddy.ModuleMap{{"test_auto_peek": json.RawMessage("{}")}},
				HandlersRaw:    []json.RawMessage{json.RawMessage(fmt.Sprintf(`{"handler":"test_auto_peek","preserve":%v}`, preserve))},
			}}
			if err := routes.Provision(ctx); err != nil {
				t.Fatal(err)
			}
			listener, err := net.ListenTCP("tcp", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
			if err != nil {
				t.Fatal(err)
			}
			defer listener.Close()
			client, err := net.DialTCP("tcp", nil, listener.Addr().(*net.TCPAddr))
			if err != nil {
				t.Fatal(err)
			}
			defer client.Close()
			server, err := listener.AcceptTCP()
			if err != nil {
				t.Fatal(err)
			}
			defer server.Close()
			client.SetDeadline(time.Now().Add(3 * time.Second))
			server.SetDeadline(time.Now().Add(3 * time.Second))
			if _, err = client.Write([]byte("abc")); err != nil {
				t.Fatal(err)
			}
			client.CloseWrite()
			cx := WrapConnection(server, nil, zap.NewNop())
			if cx.kernelPeekMode {
				t.Fatal("peek enabled without route declaration")
			}
			if err = routes.Compile(zap.NewNop(), time.Second, nopHandler{}).Handle(cx); err != nil {
				t.Fatal(err)
			}
			reply := make([]byte, 2)
			if _, err = io.ReadFull(client, reply); err != nil || string(reply) != "ok" {
				t.Fatalf("reply=%q err=%v", reply, err)
			}
		})
	}
}
