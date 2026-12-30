//go:build linux && amd64 && se_ready && se_nonblocking

package layer4

import (
	"bytes"
	"io"
	"net"
	"testing"
	"time"

	"go.uber.org/zap"
)

type tableMatch struct {
	*opaqueTest
	accepts  bool
	complete bool
	parsed   int
}

func (m *tableMatch) SEStaticSNI() bool      { return true }
func (m *tableMatch) SEExclusiveMatch() bool { return true }
func (m *tableMatch) SEParseSNI(p []byte) (string, bool) {
	m.parsed++
	return "one.test", m.complete
}
func (m *tableMatch) SEMatchesSNI(name string) bool { return m.accepts && name == "one.test" }
func (m *tableMatch) Match(cx *Connection) (bool, error) {
	return m.accepts, nil
}

type tableTerminal struct {
	calls    int
	ordinary bool
	received []byte
}

func (h *tableTerminal) SEStaticTerminal() bool { return true }
func (h *tableTerminal) Handle(cx *Connection, _ Handler) error {
	h.calls++
	h.ordinary = cx.Replacer() != nil
	h.received = make([]byte, 4097)
	_, err := io.ReadFull(cx, h.received)
	return err
}
func TestSETableDispatch(t *testing.T) {
	for _, mode := range []string{"fast", "fragment", "miss", "generic", "prior", "first"} {
		t.Run(mode, func(t *testing.T) {
			ln, e := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
			if e != nil {
				t.Fatal(e)
			}
			defer ln.Close()
			client, e := net.DialTCP("tcp4", nil, ln.Addr().(*net.TCPAddr))
			if e != nil {
				t.Fatal(e)
			}
			defer client.Close()
			conn, e := ln.AcceptTCP()
			if e != nil {
				t.Fatal(e)
			}
			defer conn.Close()
			data := bytes.Repeat([]byte{0x16, 0x04, 0x08, 0xff}, 1025)[:4097]
			if _, e = client.Write(data); e != nil {
				t.Fatal(e)
			}
			client.CloseWrite()
			first := &tableMatch{accepts: mode == "first", complete: mode != "fragment"}
			last := &tableMatch{accepts: mode != "miss", complete: true}
			a, b := new(tableTerminal), new(tableTerminal)
			routes := RouteList{
				&Route{matcherSets: MatcherSets{{first}}, handlers: Handlers{a}},
				&Route{matcherSets: MatcherSets{{last}}, handlers: Handlers{b}},
			}
			if mode == "generic" {
				routes[0].matcherSets = MatcherSets{{first, &opaqueTest{}}}
			}
			if mode == "prior" {
				routes[0].handlers = Handlers{&seRouteProbe{Action: "continue"}, a}
			}
			log := zap.NewNop()
			s := Server{logger: log, MatchingTimeout: 1000000000, seTable: routes.simpleTable(),
				compiledRoute: routes.Compile(log, time.Second, nopHandler{}), seExclusive: routes.exclusiveMatches()}
			s.handle(conn)
			if mode == "miss" {
				if a.calls+b.calls != 0 {
					t.Fatal("route chosen on miss")
				}
				return
			}
			if mode == "first" {
				a, b = b, a
			}
			if a.calls != 0 || b.calls != 1 || !bytes.Equal(b.received, data) {
				t.Fatalf("calls %d/%d, replayed %d", a.calls, b.calls, len(b.received))
			}
			wantNormal := mode == "generic" || mode == "prior" || mode == "fragment"
			if b.ordinary != wantNormal {
				t.Fatalf("expected ordinary path %v", wantNormal)
			}
			if last.parsed != 0 || first.parsed > 1 || !wantNormal && first.parsed != 1 {
				t.Fatal("duplicate or missing parse")
			}
		})
	}
}
