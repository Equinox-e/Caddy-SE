//go:build linux && amd64 && se_ready && se_nonblocking && cgo

package l4proxy

import (
	"bytes"
	"io"
	"testing"
	"time"
)

func TestSEOfferBeforeFirstRead(t *testing.T) {
	b, p, l := seFixture(t)
	if b.cells != nil {
		t.Fatal("cold allocation")
	}
	for n := 0; n < 9; n++ {
		c, u := seAdmit(t, b, p, l)
		b.mu.Lock()
		id := b.serial
		slot := b.cells[id%512]
		f := b.conns[id]
		ok := uint64(slot.id) == id && int(slot.upstream) == f.up && int(slot.downstream) == f.down
		b.mu.Unlock()
		if !ok {
			t.Fatal("unpublished pair", n)
		}
		msg := bytes.Repeat([]byte{0, 255, byte(n)}, 128)
		if _, e := u.Write(msg); e != nil {
			t.Fatal(e)
		}
		dst := make([]byte, len(msg))
		if _, e := io.ReadFull(c, dst); e != nil || !bytes.Equal(dst, msg) {
			t.Fatal(n, e)
		}
		c.Close()
		u.Close()
		seParkIdle(t, b)
		b.mu.Lock()
		id = uint64(b.cells[id%512].id)
		b.mu.Unlock()
		if id != 0 {
			t.Fatal("retained slot after close", id)
		}
	}
	seWait(t, b, p)
}

func TestSEOfferCollisionHalfClose(t *testing.T) {
	b, p, l := seFixture(t)
	c, u := seAdmit(t, b, p, l)
	b.mu.Lock()
	keep := b.serial
	b.serial += 511
	b.mu.Unlock()
	c2, u2 := seAdmit(t, b, p, l)
	b.mu.Lock()
	id := uint64(b.cells[keep%512].id)
	b.mu.Unlock()
	if keep != id {
		t.Fatal("overwritten live pair")
	}
	sePumpTrain(t, c2, u2, 2)
	if e := u2.CloseWrite(); e != nil {
		t.Fatal(e)
	}
	if data, e := io.ReadAll(c2); len(data) != 0 || e != nil {
		t.Fatal("EOF", e)
	}
	if _, e := c2.Write([]byte("reverse")); e != nil {
		t.Fatal(e)
	}
	if e := c2.CloseWrite(); e != nil {
		t.Fatal(e)
	}
	if data, e := io.ReadAll(u2); string(data) != "reverse" || e != nil {
		t.Fatal("reverse", e)
	}
	c2.Close()
	u2.Close()
	b.mu.Lock()
	id = uint64(b.cells[keep%512].id)
	b.mu.Unlock()
	if keep != id {
		t.Fatal("collision cleared a different pair")
	}
	sePumpTrain(t, c, u, 4)
	c.Close()
	u.Close()
	seWait(t, b, p)
}

// A connection can become readable before the flow table is published.
// The slow path must consume any already buffered bytes exactly once.
func TestSEOfferEarlyData(t *testing.T) {
	b, p, l := seFixture(t)
	c0, u0 := seAdmit(t, b, p, l)
	sePumpTrain(t, c0, u0, 7)
	for i := 0; i < 80; i++ {
		c, d := fastPair(t)
		whole := time.Now().Add(4 * time.Second)
		c.SetDeadline(whole)
		l.SetDeadline(whole)
		msg := bytes.Repeat([]byte{byte(i), 255, 0, 131}, 2055)
		if _, e := c.Write(msg); e != nil {
			t.Fatal(e)
		}
		if e := c.CloseWrite(); e != nil {
			t.Fatal(e)
		}
		if used, e := b.open(d, p, []byte("hdr-"), []byte("hello/")); e != nil || !used {
			t.Fatal(e)
		}
		u, e := l.AcceptUnix()
		if e != nil {
			t.Fatal(e)
		}
		u.SetDeadline(whole)
		if data, e := io.ReadAll(u); e != nil || !bytes.Equal(data, append([]byte("hdr-hello/"), msg...)) {
			t.Fatal("data", len(data), e)
		}
		if _, e = u.Write(msg); e != nil {
			t.Fatal(e)
		}
		u.Close()
		if data, e := io.ReadAll(c); e != nil || !bytes.Equal(data, msg) {
			t.Fatal("response", len(data), e)
		}
		c.Close()
	}
	c0.Close()
	u0.Close()
	seWait(t, b, p)
}
