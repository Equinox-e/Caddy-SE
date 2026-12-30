//go:build linux && amd64 && se_ready && se_nonblocking && cgo

package l4proxy

import (
	"bytes"
	"io"
	"testing"
	"time"
)

func TestSEHalfReversePressure(t *testing.T) {
	b, p, l := seFixture(t)
	for k := 0; k < 8; k++ {
		c, u := seAdmit(t, b, p, l)
		sePumpTrain(t, c, u, byte(44+k))
		if e := c.CloseWrite(); e != nil {
			t.Fatal(e)
		}
		if data, e := io.ReadAll(u); len(data) != 0 || e != nil {
			t.Fatal("EOF", len(data), e)
		}
		if e := u.SetWriteBuffer(65536); e != nil {
			t.Fatal(e)
		}
		payload := bytes.Repeat([]byte{9, byte(k), 214, 0, 45}, 340211)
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
		case <-time.After(12 * time.Millisecond):
		case e := <-done:
			t.Fatal("missing pressure", e)
		}
		got, e := io.ReadAll(c)
		if e != nil || !bytes.Equal(got, payload) {
			t.Fatal("reply", len(got), e)
		}
		if e = <-done; e != nil {
			t.Fatal(e)
		}
		c.Close()
		u.Close()
		seParkIdle(t, b)
	}
	seWait(t, b, p)
}

func TestSEHalfReverseWhileSlotCollides(t *testing.T) {
	b, p, l := seFixture(t)
	for k := 0; k < 16; k++ {
		c, u := seAdmit(t, b, p, l)
		sePumpTrain(t, c, u, byte(k))
		if e := u.CloseWrite(); e != nil {
			t.Fatal(e)
		}
		if data, e := io.ReadAll(c); len(data) != 0 || e != nil {
			t.Fatal("EOF", len(data), e)
		}
		b.mu.Lock()
		b.serial += 511
		b.mu.Unlock()
		next, up := seAdmit(t, b, p, l)
		sePumpTrain(t, next, up, byte(90+k))
		next.Close()
		up.Close()
		payload := bytes.Repeat([]byte{byte(k), 143, 0}, 8203)
		if _, e := c.Write(payload); e != nil {
			t.Fatal(e)
		}
		if e := c.CloseWrite(); e != nil {
			t.Fatal(e)
		}
		if data, e := io.ReadAll(u); e != nil || !bytes.Equal(data, payload) {
			t.Fatal("backward", len(data), e)
		}
		c.Close()
		u.Close()
		seParkIdle(t, b)
	}
	seWait(t, b, p)
}
