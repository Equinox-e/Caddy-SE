package l4proxy

import (
	"io"
	"net"
	"testing"
	"time"

	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
)

func startCountingPeer(t *testing.T) (*net.TCPListener, *peer) {
	t.Helper()
	l, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { l.Close() })
	addr, err := parseAddress(l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	return l, &peer{address: addr}
}

func TestProxyFastPathConnectionCount(t *testing.T) {
	l, p := startCountingPeer(t)
	u := &Upstream{peers: []*peer{p}, MaxConnections: 1}
	h := &Handler{logger: zap.NewNop(), LoadBalancing: &LoadBalancing{SelectionPolicy: &FirstSelection{}}, Upstreams: UpstreamPool{u}}
	for i := 0; i < 4; i++ {
		client, down := fastPair(t)
		done := make(chan error, 1)
		go func() { done <- h.Handle(layer4.WrapConnection(down, []byte("hello"), h.logger), nil) }()
		l.SetDeadline(time.Now().Add(2 * time.Second))
		backend, err := l.AcceptTCP()
		if err != nil {
			t.Fatal(err)
		}
		backend.SetDeadline(time.Now().Add(2 * time.Second))
		b := make([]byte, 5)
		if _, err := io.ReadFull(backend, b); err != nil || string(b) != "hello" {
			backend.Close()
			t.Fatal(b, err)
		}
		if u.available() || p.getNumConns() != 1 {
			backend.Close()
			t.Fatal("did not count the active stream")
		}
		client.CloseWrite()
		backend.Close()
		select {
		case err := <-done:
			if err != nil {
				t.Fatal(err)
			}
		case <-time.After(3 * time.Second):
			t.Fatal("relay did not finish")
		}
		if n := p.getNumConns(); n != 0 || !u.available() {
			t.Fatalf("after close: count=%d, available=%t", n, u.available())
		}
	}
}

func TestProxyFastPathCountOnPartialDial(t *testing.T) {
	l, p := startCountingPeer(t)
	h := &Handler{logger: zap.NewNop()}
	u := &Upstream{peers: []*peer{p, {dialAddr: "127.0.0.1:bad-port"}}, MaxConnections: 1}
	_, down := fastPair(t)
	cx := layer4.WrapConnection(down, []byte("never send"), h.logger)
	conns, err := h.dialPeers(u, cx.Replacer(), cx)
	if err == nil || len(conns) > 0 {
		t.Fatal("invalid address accepted")
	}
	if n := p.getNumConns(); n != 0 || !u.available() {
		t.Fatalf("failure leaked connection count: %d", n)
	}
	l.SetDeadline(time.Now().Add(2 * time.Second))
	backend, err := l.AcceptTCP()
	if err != nil {
		t.Fatal(err)
	}
	defer backend.Close()
	backend.SetReadDeadline(time.Now().Add(2 * time.Second))
	if n, err := backend.Read(make([]byte, 1)); n != 0 || err != io.EOF {
		t.Fatalf("unexpected data or leak: %d %v", n, err)
	}
	if string(cx.MatchingBytes()) != "never send" {
		t.Fatal("failed dial consumed downstream data")
	}
}
