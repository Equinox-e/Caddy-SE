package l4proxy

import (
	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
	"io"
	"net"
	"strings"
	"testing"
	"time"
)

func fastPair(t *testing.T) (*net.TCPConn, *net.TCPConn) {
	t.Helper()
	l, e := net.ListenTCP("tcp", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if e != nil {
		t.Fatal(e)
	}
	defer l.Close()
	c, e := net.DialTCP("tcp", nil, l.Addr().(*net.TCPAddr))
	if e != nil {
		t.Fatal(e)
	}
	s, e := l.AcceptTCP()
	if e != nil {
		t.Fatal(e)
	}
	c.SetDeadline(time.Now().Add(5 * time.Second))
	s.SetDeadline(time.Now().Add(5 * time.Second))
	t.Cleanup(func() { c.Close(); s.Close() })
	return c, s
}
func TestProxyFastPathHalfCloseAndBufferedHello(t *testing.T) {
	for _, n := range []int{1, 2} {
		t.Run(string(rune('0'+n)), func(t *testing.T) {
			client, down := fastPair(t)
			var ups []net.Conn
			done := make(chan struct{})
			errs := make(chan error, n)
			for i := 0; i < n; i++ {
				up, backend := fastPair(t)
				ups = append(ups, up)
				go func() {
					b, e := io.ReadAll(backend)
					if e == nil && string(b) != "hellopayload" {
						e = io.ErrUnexpectedEOF
					}
					if e == nil {
						_, e = backend.Write([]byte("reply"))
					}
					backend.CloseWrite()
					errs <- e
				}()
			}
			h := &Handler{logger: zap.NewNop()}
			cx := layer4.WrapConnection(down, []byte("hello"), zap.NewNop())
			go func() { h.proxy(cx, ups); close(done) }()
			client.Write([]byte("payload"))
			client.CloseWrite()
			b, e := io.ReadAll(client)
			if e != nil || string(b) != strings.Repeat("reply", n) {
				t.Fatalf("response %q err %v", b, e)
			}
			for i := 0; i < n; i++ {
				if e := <-errs; e != nil {
					t.Fatal(e)
				}
			}
			select {
			case <-done:
			case <-time.After(5 * time.Second):
				t.Fatal("proxy did not finish after half-close")
			}
		})
	}
}
