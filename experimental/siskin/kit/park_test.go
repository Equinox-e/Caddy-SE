//go:build linux && amd64 && se_ready && se_nonblocking

package l4proxy

import (
	"bytes"
	"io"
	"testing"
	"time"
)

func seParkIdle(t *testing.T, b *seBatch) {
	t.Helper()
	until := time.Now().Add(4 * time.Second)
	for {
		b.mu.Lock()
		empty := len(b.conns) == 0 && !b.dedicated
		b.mu.Unlock()
		if empty {
			return
		}
		if time.Now().After(until) {
			t.Fatal("relay still holds the polling slot")
		}
		time.Sleep(time.Millisecond)
	}
}
func TestSEParkIdleCycles(t *testing.T) {
	b, p, l := seFixture(t)
	seParkIdle(t, b)
	for i := 0; i < 80; i++ {
		c, u := seAdmit(t, b, p, l)
		b.mu.Lock()
		active := b.dedicated && len(b.conns) == 1
		b.mu.Unlock()
		if !active {
			t.Fatalf("missing poll slot at %d", i)
		}
		payload := bytes.Repeat([]byte{byte(i), 255}, 4096)
		if _, e := c.Write(payload); e != nil {
			t.Fatal(e)
		}
		if e := c.CloseWrite(); e != nil {
			t.Fatal(e)
		}
		got, e := io.ReadAll(u)
		if e != nil || !bytes.Equal(got, append([]byte("intro-first-"), payload...)) {
			t.Fatal("incomplete stream", i, e, len(got))
		}
		if _, e := u.Write(payload); e != nil {
			t.Fatal(e)
		}
		if e = u.CloseWrite(); e != nil {
			t.Fatal(e)
		}
		got, e = io.ReadAll(c)
		if e != nil || !bytes.Equal(got, payload) {
			t.Fatal("reply", i, e, len(got))
		}
		c.Close()
		u.Close()
		seParkIdle(t, b)
		if p.getNumConns() != 0 {
			t.Fatal("stale peer")
		}
	}
	seWait(t, b, p)
}
func TestSEParkCapacityFallback(t *testing.T) {
	b, p, l := seFixture(t)
	until := time.Now().Add(3 * time.Second)
	for len(sePollSlots) != 0 && time.Now().Before(until) {
		time.Sleep(time.Millisecond)
	}
	if len(sePollSlots) != 0 {
		t.Fatal("stale slots before test")
	}
	count := 0
	defer func() {
		for count > 0 {
			<-sePollSlots
			count--
		}
	}()
	for count < cap(sePollSlots) {
		sePollSlots <- struct{}{}
		count++
	}
	c, d := fastPair(t)
	d.SetDeadline(time.Now().Add(2 * time.Second))
	c.SetDeadline(time.Now().Add(2 * time.Second))
	if ok, e := b.open(d, p, []byte("intro"), nil); ok || e != nil {
		t.Fatal("fallback after commitment", ok, e)
	}
	if _, e := d.Write([]byte("untouched")); e != nil {
		t.Fatal(e)
	}
	q := make([]byte, len("untouched"))
	if _, e := io.ReadFull(c, q); e != nil || string(q) != "untouched" {
		t.Fatal(e)
	}
	l.SetDeadline(time.Now().Add(10 * time.Millisecond))
	if u, e := l.AcceptUnix(); e == nil {
		u.Close()
		t.Fatal("unexpected fallback dial")
	}
	<-sePollSlots
	count--
	client, up := seAdmit(t, b, p, l)
	client.Close()
	up.Close()
	seParkIdle(t, b)
	seWait(t, b, p)
}
func TestSEParkIdleDrain(t *testing.T) {
	for range 24 {
		b, p, _ := seFixture(t)
		seWait(t, b, p)
	}
}
func TestSEParkBurstIndependent(t *testing.T) {
	b, p, l := seFixture(t)
	var closeBoth []func()
	for i := 0; i < 96; i++ {
		c, u := seAdmit(t, b, p, l)
		tag := []byte{byte(i), byte(i ^ 93), 0}
		if _, e := c.Write(tag); e != nil {
			t.Fatal(e)
		}
		closeBoth = append(closeBoth, func() {
			defer c.Close()
			defer u.Close()
			want := append([]byte("intro-first-"), tag...)
			got := make([]byte, len(want))
			if _, e := io.ReadFull(u, got); e != nil || !bytes.Equal(got, want) {
				t.Fatal("prefix", i, e)
			}
			if _, e := u.Write(tag); e != nil {
				t.Fatal(e)
			}
			if e := u.CloseWrite(); e != nil {
				t.Fatal(e)
			}
			resp, e := io.ReadAll(c)
			if e != nil || !bytes.Equal(resp, tag) {
				t.Fatal("wrong response", i, e)
			}
		})
	}
	b.drain()
	for i := len(closeBoth) - 1; i >= 0; i-- {
		closeBoth[i]()
	}
	seWait(t, b, p)
}
