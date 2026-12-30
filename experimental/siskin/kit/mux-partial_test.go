//go:build linux && amd64 && se_ready && se_nonblocking

package l4proxy

import (
	"bytes"
	"io"
	"net"
	"sync"
	"testing"

	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
)

// Use the actual limit on a TLS matcher prefix and a smaller Unix send
// buffer to force a successful partial send on the production admission path.
func TestSEMuxPrefixPartial(t *testing.T) {
	c, d, u, b := muxSockets(t)
	if err := u.SetWriteBuffer(2048); err != nil {
		t.Fatal(err)
	}
	l := loopForTest(t)
	p := new(peer)
	p.countConn(1)
	pre := make([]byte, layer4.MaxMatchingBytes)
	for i := range pre {
		pre[i] = byte((i*71 + i/137) % 239)
	}
	cx := layer4.WrapConnection(d, pre, zap.NewNop())
	if l.admit(cx, d, u, p) {
		t.Fatal("expected a short write")
	}
	remaining := len(cx.MatchingBytes())
	if remaining <= 0 || remaining >= len(pre) {
		t.Fatalf("no short write, %d of %d left", remaining, len(pre))
	}
	t.Logf("prefix %d written %d pending %d", len(pre), len(pre)-remaining, remaining)
	if p.getNumConns() != 1 {
		t.Fatal("lost fallback ownership")
	}
	h := Handler{logger: zap.NewNop()}
	done := make(chan bool, 1)
	go func() { done <- h.tryReadyRelay(cx, []net.Conn{u}) }()
	tail := []byte("first-application-payload")
	if _, err := c.Write(tail); err != nil {
		t.Fatal(err)
	}
	if err := c.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	got, err := io.ReadAll(b)
	if err != nil || !bytes.Equal(got, append(bytes.Clone(pre), tail...)) {
		t.Fatal("prefix duplicated or lost", len(got), err)
	}
	if _, err = b.Write([]byte("reverse")); err != nil {
		t.Fatal(err)
	}
	if err = b.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	got, err = io.ReadAll(c)
	if err != nil || string(got) != "reverse" || !<-done {
		t.Fatal("bad reverse relay", err)
	}
	p.countConn(-1)
	waitLoop(t, l, p)
}

// A cleanup racing new admissions must neither drop accepted streams
// nor consume ownership of rejected ones.
func TestSEMuxConcurrentDrain(t *testing.T) {
	l := loopForTest(t)
	p := new(peer)
	var wg sync.WaitGroup
	start := make(chan struct{})
	for j := 0; j < 20; j++ {
		c, d, u, b := muxSockets(t)
		wg.Add(1)
		go func() {
			defer wg.Done()
			p.countConn(1)
			<-start
			cx := layer4.WrapConnection(d, nil, zap.NewNop())
			if !l.admit(cx, d, u, p) {
				p.countConn(-1)
				return
			}
			if _, err := c.Write([]byte{byte(j)}); err != nil {
				t.Error(err)
				return
			}
			c.CloseWrite()
			b.CloseWrite()
			got, err := io.ReadAll(b)
			if err != nil || !bytes.Equal(got, []byte{byte(j)}) {
				t.Error("wrong peer", err)
			}
		}()
	}
	close(start)
	l.drain()
	wg.Wait()
	waitLoop(t, l, p)
}
