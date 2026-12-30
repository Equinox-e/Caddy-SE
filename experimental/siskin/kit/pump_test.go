//go:build linux && amd64 && se_ready && se_nonblocking

package l4proxy

import (
	"bytes"
	"io"
	"net"
	"testing"
	"time"
)

func sePumpTrain(t *testing.T, c *net.TCPConn, u *net.UnixConn, marker byte) {
	t.Helper()
	v := make([]byte, len("intro-first-"))
	if _, e := io.ReadFull(u, v); e != nil || string(v) != "intro-first-" {
		t.Fatal("bad header", e)
	}
	for i := 0; i < 5; i++ {
		want := []byte{marker, byte(i), 0}
		if _, e := c.Write(want); e != nil {
			t.Fatal(e)
		}
		if _, e := io.ReadFull(u, v[:len(want)]); e != nil || !bytes.Equal(want, v[:len(want)]) {
			t.Fatal("training loss", i, e)
		}
		if _, e := u.Write(want); e != nil {
			t.Fatal(e)
		}
		if _, e := io.ReadFull(c, v[:len(want)]); e != nil || !bytes.Equal(want, v[:len(want)]) {
			t.Fatal("training reply", i, e)
		}
	}
}
func TestSEPumpCacheCollision(t *testing.T) {
	b, p, l := seFixture(t)
	b.mu.Lock()
	b.serial = 1 << 41
	b.mu.Unlock()
	c1, u1 := seAdmit(t, b, p, l)
	sePumpTrain(t, c1, u1, 1)
	b.mu.Lock()
	b.serial += 511
	b.mu.Unlock()
	c2, u2 := seAdmit(t, b, p, l)
	sePumpTrain(t, c2, u2, 2)
	for round := 0; round < 140; round++ {
		a := bytes.Repeat([]byte{1, byte(round)}, 373)
		x := bytes.Repeat([]byte{2, byte(round)}, 373)
		if _, e := u1.Write(a); e != nil {
			t.Fatal(e)
		}
		if _, e := c2.Write(x); e != nil {
			t.Fatal(e)
		}
		v := make([]byte, len(a))
		if _, e := io.ReadFull(c1, v); e != nil || !bytes.Equal(v, a) {
			t.Fatal("crossed streams", round, e)
		}
		if _, e := io.ReadFull(u2, v); e != nil || !bytes.Equal(v, x) {
			t.Fatal("crossed streams", round, e)
		}
	}
	u1.Close()
	c1.Close()
	if _, e := c2.Write([]byte("next")); e != nil {
		t.Fatal(e)
	}
	out := make([]byte, 4)
	if _, e := io.ReadFull(u2, out); e != nil || string(out) != "next" {
		t.Fatal("stale descriptor", e)
	}
	c2.Close()
	u2.Close()
	seWait(t, b, p)
}

func TestSEPumpBackpressure(t *testing.T) {
	b, p, l := seFixture(t)
	c, u := seAdmit(t, b, p, l)
	sePumpTrain(t, c, u, 9)
	if e := u.SetWriteBuffer(65536); e != nil {
		t.Fatal(e)
	}
	payload := make([]byte, 2*1024*1024+119)
	for i := range payload {
		payload[i] = byte(i ^ (i >> 7) ^ (i >> 15))
	}
	done := make(chan error, 1)
	go func() {
		n, e := u.Write(payload)
		if e == nil && n != len(payload) {
			e = io.ErrShortWrite
		}
		if e == nil {
			e = u.CloseWrite()
		}
		done <- e
	}()
	select {
	case <-time.After(25 * time.Millisecond):
	case e := <-done:
		t.Fatal("did not block", e)
	}
	b.drain()
	got, e := io.ReadAll(c)
	if e != nil || !bytes.Equal(got, payload) {
		t.Fatal("partial send", len(got), e)
	}
	if e := <-done; e != nil {
		t.Fatal(e)
	}
	if _, e := c.Write([]byte("after EOF")); e != nil {
		t.Fatal(e)
	}
	if e := c.CloseWrite(); e != nil {
		t.Fatal(e)
	}
	r, e := io.ReadAll(u)
	if e != nil || string(r) != "after EOF" {
		t.Fatal("wrong half close", e)
	}
	c.Close()
	u.Close()
	seWait(t, b, p)
}

func TestSEPumpRestartAfterReset(t *testing.T) {
	b, p, l := seFixture(t)
	for i := 0; i < 30; i++ {
		c, u := seAdmit(t, b, p, l)
		sePumpTrain(t, c, u, byte(i))
		if e := c.SetLinger(0); e != nil {
			t.Fatal(e)
		}
		c.Close()
		_, _ = u.Write([]byte("closing"))
		u.Close()
		seParkIdle(t, b)
	}
	seWait(t, b, p)
}
