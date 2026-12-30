//go:build linux && amd64 && se_ready && se_nonblocking && cgo

package l4proxy

import (
	"bytes"
	"io"
	"testing"
	"time"
)

func TestSEReturnLimits(t *testing.T) {
	for _, shared := range []bool{false, true} {
		def := seRelayNormal
		if shared {
			def = 65536
		}
		for value, want := range map[string]int{"": def, "0": seRelayNormal, "32": 32768, "64": 65536, "144": 147456, "-1": 32768, "999": 32768, "15": 32768} {
			if got := seReplyLimit(value, shared); got != want {
				t.Fatalf("%t %s %d", shared, value, got)
			}
		}
	}
}
func TestSEReturnOwner(t *testing.T) {
	var a, b seFlow
	g := seBurstBudget{limit: 65536, reply: 147456}
	if g.readSide(0) != 65536 || g.readSide(1) != 147456 {
		t.Fatal("limits")
	}
	body := bytes.Repeat([]byte{27}, 147457)
	if g.keep(&a, 2, body[:8]) == nil || g.keep(&a, -1, body[:1]) == nil || g.keep(&a, 1, body) == nil || g.owner != nil {
		t.Fatal("bounds")
	}
	if g.keep(&a, 1, body[:147456]) != nil || g.heldSide != 1 || g.owner != &a {
		t.Fatal("claim")
	}
	body[1] = 0
	if a.pending[1][1] != 27 || g.keep(&a, 1, body[:10]) == nil {
		t.Fatal("storage")
	}
	if g.readSide(0) != seRelayNormal || g.readSide(1) != seRelayNormal {
		t.Fatal("parallel limit")
	}
	if g.keep(&b, 0, body[:32769]) == nil || g.keep(&a, 0, body[:32769]) == nil || g.keep(&a, 0, body[:32768]) != nil {
		t.Fatal("both paths")
	}
	a.pending[0] = nil
	a.pending[1] = a.pending[1][147455:]
	g.release(&a, false)
	g.release(&b, true)
	if g.owner != &a || g.readSide(0) != seRelayNormal {
		t.Fatal("shortened slice")
	}
	a.pending[1] = nil
	g.release(&a, false)
	if g.owner != nil || g.readSide(1) != 147456 || g.readSide(0) != 65536 {
		t.Fatal("release")
	}
	if g.keep(&b, 0, body[:65536]) != nil || g.keep(&a, 1, body[:65536]) == nil {
		t.Fatal("reverse ownership")
	}
	g.release(&b, true)
	if g.owner != nil || g.heldSide != 0 || g.readSide(1) != 147456 {
		t.Fatal("closed")
	}
}

type seDuplexWriter interface {
	io.Writer
	CloseWrite() error
}

func seReplyTrain(c seDuplexWriter, p []byte) <-chan error {
	ch := make(chan error, 1)
	go func() {
		n, e := c.Write(p)
		if e == nil && n != len(p) {
			e = io.ErrShortWrite
		}
		if e == nil {
			e = c.CloseWrite()
		}
		ch <- e
	}()
	return ch
}
func seReplyVerify(t *testing.T, c io.Reader, want []byte, ch <-chan error) {
	t.Helper()
	buf := make([]byte, len(want)+1)
	n, e := io.ReadFull(c, buf)
	if n != len(want) || e != io.ErrUnexpectedEOF || !bytes.Equal(buf[:n], want) {
		t.Fatalf("expected %d got %d error %v", len(want), n, e)
	}
	if err := <-ch; err != nil {
		t.Fatal(err)
	}
}
func seReplyBody(n int, tag byte) []byte {
	v := make([]byte, n)
	for i := range v {
		v[i] = tag ^ byte(i) ^ byte(i>>8) ^ byte(i>>16) ^ byte(i>>21)
	}
	return v
}
func TestSEReturnPressure(t *testing.T) {
	seSingleCore(t)
	t.Setenv("CADDY_SE_EXPERIMENT_RETURN_KIB", "144")
	t.Setenv("CADDY_SE_EXPERIMENT_RELAY_KIB", "144")
	a, b := sePairFixture(t)
	x, u := a.open(t)
	y, v := b.open(t)
	defer x.Close()
	defer u.Close()
	defer y.Close()
	defer v.Close()
	if e := u.SetWriteBuffer(65536); e != nil {
		t.Fatal(e)
	}
	if e := v.SetWriteBuffer(65536); e != nil {
		t.Fatal(e)
	}
	// Both replies exceed the send buffers of the private TCP endpoints.
	left, right := seReplyBody((4<<20)+311, 42), seReplyBody((4<<20)+513, 97)
	d1, d2 := seReplyTrain(u, left), seReplyTrain(v, right)
	select {
	case <-time.After(14 * time.Millisecond):
	case e := <-d1:
		t.Fatalf("first reply did not block %v", e)
	case e := <-d2:
		t.Fatalf("second reply did not block %v", e)
	}
	a.batch.drain()
	seReplyVerify(t, y, right, d2)
	tail := seReplyBody(33057, 81)
	seReplyVerify(t, v, tail, seReplyTrain(y, tail))
	seReplyVerify(t, x, left, d1)
	seReplyVerify(t, u, tail, seReplyTrain(x, tail))
	b.batch.drain()
	seWait(t, a.batch, a.target)
}
func TestSEReturnCrossFlow(t *testing.T) {
	seSingleCore(t)
	t.Setenv("CADDY_SE_EXPERIMENT_RETURN_KIB", "")
	t.Setenv("CADDY_SE_EXPERIMENT_RELAY_KIB", "64")
	a, b := sePairFixture(t)
	x, u := a.open(t)
	y, v := b.open(t)
	defer x.Close()
	defer u.Close()
	defer y.Close()
	defer v.Close()
	large, other := seReplyBody(3250063, 55), seReplyBody(2715121, 87)
	rx, tx := seReplyTrain(u, large), seReplyTrain(x, other)
	sePairExchange(t, y, v, 212)
	b.batch.drain()
	seReplyVerify(t, x, large, rx)
	seReplyVerify(t, u, other, tx)
	a.batch.drain()
	seWait(t, a.batch, a.target)
}
