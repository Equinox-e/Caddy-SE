//go:build linux && amd64 && se_ready && se_nonblocking

package l4proxy

import (
	"bytes"
	"io"
	"net"
	"path/filepath"
	"testing"
	"time"

	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
)

func muxSockets(t *testing.T) (*net.TCPConn, *net.TCPConn, *net.UnixConn, *net.UnixConn) {
	t.Helper()
	client, down := fastPair(t)
	path := filepath.Join(t.TempDir(), "up")
	addr := &net.UnixAddr{Name: path, Net: "unix"}
	ln, e := net.ListenUnix("unix", addr)
	if e != nil {
		t.Fatal(e)
	}
	defer ln.Close()
	up, e := net.DialUnix("unix", nil, addr)
	if e != nil {
		t.Fatal(e)
	}
	back, e := ln.AcceptUnix()
	if e != nil {
		t.Fatal(e)
	}
	back.SetDeadline(time.Now().Add(5 * time.Second))
	t.Cleanup(func() { up.Close(); back.Close() })
	return client, down, up, back
}
func loopForTest(t *testing.T) *streamLoop {
	l, e := newStreamLoop(zap.NewNop())
	if e != nil {
		t.Fatal(e)
	}
	t.Cleanup(l.drain)
	return l
}
func waitLoop(t *testing.T, l *streamLoop, p *peer) {
	t.Helper()
	l.drain()
	l.drain()
	select {
	case <-l.done:
	case <-time.After(4 * time.Second):
		t.Fatal("drain timeout")
	}
	if p.getNumConns() != 0 {
		t.Fatal("peer count", p.getNumConns())
	}
}
func TestSEMuxFullDuplex(t *testing.T) {
	c, d, u, b := muxSockets(t)
	l := loopForTest(t)
	p := new(peer)
	p.countConn(1)
	if e := u.SetWriteBuffer(2048); e != nil {
		t.Fatal(e)
	}
	if e := d.SetWriteBuffer(2048); e != nil {
		t.Fatal(e)
	}
	pre := []byte("early-headers")
	if !l.admit(layer4.WrapConnection(d, pre, zap.NewNop()), d, u, p) {
		t.Fatal("not admitted")
	}
	l.drain()
	select {
	case <-l.done:
		t.Fatal("stopped with live socket")
	default:
	}
	a1 := bytes.Repeat([]byte{22, 33, 44, 55, 66, 77, 88}, 300003)
	a2 := bytes.Repeat([]byte{9, 8, 7, 6, 5}, 500009)
	send := func(dst readyStream, data []byte, ch chan error) {
		n, e := dst.Write(data)
		if n != len(data) && e == nil {
			e = io.ErrShortWrite
		}
		if e == nil {
			e = dst.CloseWrite()
		}
		ch <- e
	}
	ch := make(chan error, 4)
	go send(c, a1, ch)
	go send(b, a2, ch)
	time.Sleep(20 * time.Millisecond)
	recv := func(src net.Conn, expected []byte) {
		data, e := io.ReadAll(src)
		if !bytes.Equal(data, expected) && e == nil {
			e = io.ErrUnexpectedEOF
		}
		ch <- e
	}
	go recv(c, a2)
	go recv(b, append(bytes.Clone(pre), a1...))
	for range 4 {
		if err := <-ch; err != nil {
			t.Fatal(err)
		}
	}
	waitLoop(t, l, p)
}
func TestSEMuxBlockedAndHalfClose(t *testing.T) {
	l := loopForTest(t)
	p := new(peer)
	c, d, u, b := muxSockets(t)
	p.countConn(1)
	u.SetWriteBuffer(2048)
	c.SetWriteBuffer(4096)
	if !l.admit(layer4.WrapConnection(d, nil, zap.NewNop()), d, u, p) {
		t.Fatal("first")
	}
	large := bytes.Repeat([]byte("01234567"), 512000)
	end := make(chan error, 1)
	go func() {
		_, e := c.Write(large)
		if e == nil {
			e = c.CloseWrite()
		}
		end <- e
	}()
	time.Sleep(15 * time.Millisecond)
	if _, e := b.Write([]byte("peer-first")); e != nil {
		t.Fatal(e)
	}
	b.CloseWrite()
	if msg, e := io.ReadAll(c); e != nil || string(msg) != "peer-first" {
		t.Fatal(e, len(msg))
	}
	for j := 0; j < 20; j++ {
		cc, dd, uu, bb := muxSockets(t)
		p.countConn(1)
		if !l.admit(layer4.WrapConnection(dd, []byte("H"), zap.NewNop()), dd, uu, p) {
			t.Fatal("next")
		}
		cc.Write([]byte{byte(j)})
		cc.CloseWrite()
		v, e := io.ReadAll(bb)
		if e != nil || !bytes.Equal(v, []byte{'H', byte(j)}) {
			t.Fatal("forward", v, e)
		}
		bb.Write([]byte{byte(j + 1)})
		bb.CloseWrite()
		v, e = io.ReadAll(cc)
		if e != nil || !bytes.Equal(v, []byte{byte(j + 1)}) {
			t.Fatal("reverse", v, e)
		}
		cc.Close()
		bb.Close()
	}
	select {
	case e := <-end:
		t.Fatal("not backpressured", e)
	default:
	}
	v, e := io.ReadAll(b)
	if e != nil || !bytes.Equal(v, large) {
		t.Fatal(e, len(v))
	}
	if err := <-end; err != nil {
		t.Fatal(err)
	}
	waitLoop(t, l, p)
}
func TestSEMuxResumeAfterDrain(t *testing.T) {
	c, d, u, b := muxSockets(t)
	l := loopForTest(t)
	p := new(peer)
	waitLoop(t, l, p)
	cx := layer4.WrapConnection(d, []byte("prefix"), zap.NewNop())
	if l.admit(cx, d, u, p) {
		t.Fatal("admitted into drained handler")
	}
	h := Handler{logger: zap.NewNop()}
	done := make(chan bool, 1)
	go func() { done <- h.tryReadyRelay(cx, []net.Conn{u}) }()
	c.Write([]byte("body"))
	c.CloseWrite()
	msg, e := io.ReadAll(b)
	if e != nil || string(msg) != "prefixbody" {
		t.Fatal(e, len(msg))
	}
	b.CloseWrite()
	if !<-done {
		t.Fatal("missing fallback")
	}
}
func TestSEMuxEarlyClose(t *testing.T) {
	l := loopForTest(t)
	p := new(peer)
	for i := 0; i < 64; i++ {
		c, d, u, b := muxSockets(t)
		p.countConn(1)
		if !l.admit(layer4.WrapConnection(d, nil, zap.NewNop()), d, u, p) {
			t.Fatal(i)
		}
		c.SetLinger(0)
		c.Write([]byte("closing"))
		b.Write([]byte("upstream"))
		if i%2 == 0 {
			b.Close()
			c.Close()
		} else {
			c.Close()
			b.Close()
		}
	}
	waitLoop(t, l, p)
}
