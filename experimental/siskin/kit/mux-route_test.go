//go:build linux && amd64 && se_ready && se_nonblocking

package layer4

import (
	"go.uber.org/zap"
	"net"
	"testing"
	"time"
)

type streamTerminalTest struct{ handled bool }

func (*streamTerminalTest) SEStreamTerminal() {}
func (t *streamTerminalTest) Handle(cx *Connection, _ Handler) error {
	t.handled = cx.SECanDelegate()
	if t.handled {
		cx.SEDelegated()
	}
	return nil
}

type opaqueTest struct{}

func (*opaqueTest) Match(*Connection) (bool, error) { return true, nil }
func TestSEMuxOwnership(t *testing.T) {
	for _, name := range []string{"direct", "opaque", "debug", "multiple", "prior", "unowned"} {
		t.Run(name, func(t *testing.T) {
			ln, e := net.ListenTCP("tcp", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
			if e != nil {
				t.Fatal(e)
			}
			defer ln.Close()
			c, e := net.DialTCP("tcp", nil, ln.Addr().(*net.TCPAddr))
			if e != nil {
				t.Fatal(e)
			}
			defer c.Close()
			d, e := ln.AcceptTCP()
			if e != nil {
				t.Fatal(e)
			}
			defer d.Close()
			c.SetReadDeadline(time.Now().Add(2 * time.Second))
			p := new(streamTerminalTest)
			r := &Route{handlers: Handlers{p}}
			routes := RouteList{r}
			log := zap.NewNop()
			switch name {
			case "opaque":
				r.matcherSets = MatcherSets{{&opaqueTest{}}}
			case "debug":
				log = zap.NewExample()
			case "multiple":
				r.handlers = Handlers{&seRouteProbe{Action: "continue"}, p}
			case "prior":
				routes = RouteList{&Route{handlers: Handlers{&seRouteProbe{Action: "continue"}}}, r}
			}
			h := routes.Compile(log, time.Second, nopHandler{})
			srv := Server{logger: log, compiledRoute: h, seExclusive: routes.exclusiveMatches()}
			if name == "unowned" {
				if err := h.Handle(WrapConnection(d, nil, log)); err != nil || p.handled {
					t.Fatal("unowned", err)
				}
				return
			}
			srv.handle(d)
			if p.handled != (name == "direct") {
				t.Fatal("wrong ownership", p.handled)
			}
			if p.handled {
				if _, e := d.Write([]byte("x")); e != nil {
					t.Fatal(e)
				}
				var v [1]byte
				if _, e := c.Read(v[:]); e != nil || v[0] != 'x' {
					t.Fatal(e)
				}
			} else if _, e := d.Write([]byte("x")); e == nil {
				t.Fatal("not closed")
			}
		})
	}
}
