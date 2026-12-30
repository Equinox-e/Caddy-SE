//go:build linux && amd64 && se_ready && se_nonblocking && cgo

package l4proxy

import (
	"bytes"
	"io"
	"testing"
	"time"
)

func TestSEBurstLimits(t *testing.T) {
	for s, want := range map[string]int{"0": seRelayNormal, "32": seRelayNormal, "64": 65536, "144": 147456, "-1": seRelayNormal, "1536": seRelayNormal} {
		if got := seBurstLimit(s); got != want {
			t.Fatalf("%q %d != %d", s, got, want)
		}
	}
	var a, b seFlow
	g := seBurstBudget{limit: seBurstLimit("144")}
	if g.readSize() != 147456 {
		t.Fatal(g.readSize())
	}
	payload := bytes.Repeat([]byte{7}, g.limit)
	if g.keep(&a, 1, payload) == nil || g.keep(&a, 0, append(payload, 3)) == nil || g.owner != nil {
		t.Fatal("direction or length")
	}
	if g.keep(&a, 0, payload) != nil || g.owner != &a || g.readSize() != seRelayNormal {
		t.Fatal("no owner")
	}
	if g.keep(&b, 0, payload) == nil {
		t.Fatal("second hold")
	}
	if g.keep(&b, 0, payload[:seRelayNormal]) != nil {
		t.Fatal("normal write failed")
	}
	payload[0] = 1
	if a.pending[0][0] != 7 || b.pending[0][0] != 7 {
		t.Fatal("tail references scratch")
	}
	g.release(&b, true)
	if g.owner != &a {
		t.Fatal("unrelated release")
	}
	a.pending[0] = a.pending[0][len(a.pending[0])-1:]
	g.release(&a, false)
	if g.owner != &a {
		t.Fatal("released while still retaining backing store")
	}
	a.pending[0] = nil
	g.release(&a, false)
	if g.owner != nil || g.readSize() != g.limit {
		t.Fatal("completed tail")
	}
	if g.keep(&a, 0, payload) != nil {
		t.Fatal("not reusable")
	}
	g.release(&a, true)
	if g.owner != nil || g.readSize() != g.limit {
		t.Fatal("removed flow")
	}
}
func TestSEBurstTwoSendersAndHalfClose(t *testing.T) {
	t.Setenv("CADDY_SE_EXPERIMENT_RELAY_KIB", "144")
	b, p, l := seFixture(t)
	c1, u1 := seAdmit(t, b, p, l)
	c2, u2 := seAdmit(t, b, p, l)
	defer c1.Close()
	defer c2.Close()
	defer u1.Close()
	defer u2.Close()
	sePumpTrain(t, c1, u1, 5)
	sePumpTrain(t, c2, u2, 2)
	type endpoint interface {
		io.Writer
		CloseWrite() error
	}
	write := func(c endpoint, body []byte) <-chan error {
		done := make(chan error, 1)
		go func() {
			n, e := c.Write(body)
			if e == nil && n != len(body) {
				e = io.ErrShortWrite
			}
			if e == nil {
				e = c.CloseWrite()
			}
			done <- e
		}()
		return done
	}
	for _, c := range []interface{ SetWriteBuffer(int) error }{c1, c2} {
		if e := c.SetWriteBuffer(32768); e != nil {
			t.Fatal(e)
		}
	}
	one := make([]byte, 2*1024*1024+197)
	two := make([]byte, len(one)+2089)
	for i := range one {
		one[i] = byte(i ^ (i >> 12) ^ (i >> 19))
	}
	for i := range two {
		two[i] = byte(0x71 ^ (i >> 7) ^ (i >> 16))
	}
	d1, d2 := write(c1, one), write(c2, two)
	select {
	case <-time.After(22 * time.Millisecond):
	case e := <-d1:
		t.Fatal("first sender did not block", e)
	case e := <-d2:
		t.Fatal("second sender did not block", e)
	}
	b.drain()
	check := func(s io.Reader, d <-chan error, want []byte) {
		t.Helper()
		got, e := io.ReadAll(s)
		if e != nil || !bytes.Equal(got, want) {
			t.Fatalf("payload size %d want %d err %v", len(got), len(want), e)
		}
		if e := <-d; e != nil {
			t.Fatal(e)
		}
	}
	check(u2, d2, two)
	check(c2, write(u2, []byte("reply-2")), []byte("reply-2"))
	check(u1, d1, one)
	check(c1, write(u1, []byte("reply-1")), []byte("reply-1"))
	seWait(t, b, p)
}
