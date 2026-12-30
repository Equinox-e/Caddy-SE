//go:build linux && amd64 && se_ready && se_nonblocking && cgo

package l4proxy

import (
	"bytes"
	"io"
	"net"
	"runtime"
	"testing"
	"time"
)

func seSingleCore(t *testing.T) {
	t.Helper()
	n := runtime.GOMAXPROCS(1)
	t.Cleanup(func() { runtime.GOMAXPROCS(n) })
	for _, k := range []string{"CADDY_SE_EXPERIMENT_EVENT_BATCH", "CADDY_SE_EXPERIMENT_BATCH_PATH", "CADDY_SE_EXPERIMENT_SEPARATE_RELAYS"} {
		t.Setenv(k, "")
	}
}

type sePairEndpoint struct {
	batch    *seBatch
	target   *peer
	listener *net.UnixListener
}

func sePairFixture(t *testing.T) (sePairEndpoint, sePairEndpoint) {
	t.Helper()
	a, p, u := seFixture(t)
	b, q, v := seFixture(t)
	x, y := &Handler{batch: a}, &Handler{batch: b}
	if !x.SEPairRelayDuringProvision(y) {
		t.Fatal("pair rejected")
	}
	z := y.batch
	t.Cleanup(z.drain)
	if a == z || a.seRelayCore != z.seRelayCore || a.path == z.path || z.path != b.path || z.log != b.log || x.SECanPairRelay() || y.SECanPairRelay() {
		t.Fatal("independent routes required")
	}
	select {
	case <-b.done:
	case <-time.After(time.Second):
		t.Fatal("unused worker remained active")
	}
	return sePairEndpoint{a, p, u}, sePairEndpoint{z, q, v}
}
func (e sePairEndpoint) open(t *testing.T) (*net.TCPConn, *net.UnixConn) {
	t.Helper()
	c, u := seAdmit(t, e.batch, e.target, e.listener)
	sePairBytes(t, u, []byte("intro-first-"))
	return c, u
}
func sePairBytes(t *testing.T, r io.Reader, want []byte) {
	t.Helper()
	got := make([]byte, len(want))
	if _, err := io.ReadFull(r, got); err != nil || !bytes.Equal(got, want) {
		t.Fatal("mismatched data or destination", len(want), err)
	}
}
func sePairExchange(t *testing.T, c *net.TCPConn, u *net.UnixConn, mark byte) {
	t.Helper()
	req := bytes.Repeat([]byte{mark, mark + 1, mark + 7}, 3103)
	res := bytes.Repeat([]byte{mark + 2, mark + 8}, 901)
	if _, err := c.Write(req); err != nil {
		t.Fatal(err)
	}
	if err := c.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	sePairBytes(t, u, req)
	var b [1]byte
	if n, err := u.Read(b[:]); n != 0 || err != io.EOF {
		t.Fatal("missing upstream EOF", n, err)
	}
	if _, err := u.Write(res); err != nil {
		t.Fatal(err)
	}
	if err := u.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	sePairBytes(t, c, res)
	if n, err := c.Read(b[:]); n != 0 || err != io.EOF {
		t.Fatal("missing downstream EOF", n, err)
	}
	c.Close()
	u.Close()
}
func TestSEPairEligibility(t *testing.T) {
	seSingleCore(t)
	a, p, l := seFixture(t)
	b, _, _ := seFixture(t)
	x, y := &Handler{batch: a}, &Handler{batch: b}
	if x.SEPairRelayDuringProvision(x) || x.SEPairRelayDuringProvision(nil) || x.SEPairRelayDuringProvision(&Handler{}) {
		t.Fatal("invalid pairs")
	}
	runtime.GOMAXPROCS(2)
	if x.SEPairRelayDuringProvision(y) {
		t.Fatal("multicore")
	}
	runtime.GOMAXPROCS(1)
	for _, k := range []string{"CADDY_SE_EXPERIMENT_EVENT_BATCH", "CADDY_SE_EXPERIMENT_BATCH_PATH", "CADDY_SE_EXPERIMENT_SEPARATE_RELAYS"} {
		t.Setenv(k, "1")
		if x.SEPairRelayDuringProvision(y) {
			t.Fatal(k)
		}
		t.Setenv(k, "")
	}
	c, u := (sePairEndpoint{a, p, l}).open(t)
	if x.SEPairRelayDuringProvision(y) || y.SEPairRelayDuringProvision(x) {
		t.Fatal("already active worker")
	}
	sePairExchange(t, c, u, 9)
	seWait(t, a, p)
	if x.SEPairRelayDuringProvision(y) {
		t.Fatal("closed worker")
	}
}
func TestSEPairIdentityAndOrder(t *testing.T) {
	seSingleCore(t)
	a, b := sePairFixture(t)
	x, u := a.open(t)
	y, v := b.open(t)
	a.batch.mu.Lock()
	n, held, owners := len(a.batch.conns), a.batch.dedicated, a.batch.owners
	a.batch.mu.Unlock()
	if n != 2 || !held || owners != 2 || a.target.getNumConns() != 1 || b.target.getNumConns() != 1 {
		t.Fatal("shared accounting")
	}
	for k := 0; k < 14; k++ {
		p := bytes.Repeat([]byte{byte(k), 1, 0}, 2011)
		q := bytes.Repeat([]byte{byte(40 + k), 2}, 965)
		if _, e := x.Write(p); e != nil {
			t.Fatal(e)
		}
		if _, e := y.Write(q); e != nil {
			t.Fatal(e)
		}
		sePairBytes(t, v, q)
		sePairBytes(t, u, p)
		if _, e := u.Write(q); e != nil {
			t.Fatal(e)
		}
		if _, e := v.Write(p); e != nil {
			t.Fatal(e)
		}
		sePairBytes(t, x, q)
		sePairBytes(t, y, p)
	}
	sePairExchange(t, x, u, 3)
	sePairExchange(t, y, v, 63)
	a.batch.drain()
	seWait(t, b.batch, b.target)
	if a.target.getNumConns() != 0 {
		t.Fatal("owner count")
	}
}
func TestSEPairRetirement(t *testing.T) {
	seSingleCore(t)
	for _, reverse := range []bool{false, true} {
		a, b := sePairFixture(t)
		if reverse {
			a, b = b, a
		}
		x, u := a.open(t)
		a.batch.drain()
		a.batch.drain()
		c, d := fastPair(t)
		if used, e := a.batch.open(d, a.target, []byte("blocked"), nil); used || e != nil {
			t.Fatal("retired admission")
		}
		if _, e := c.Write([]byte("ok")); e != nil {
			t.Fatal(e)
		}
		d.SetReadDeadline(time.Now().Add(time.Second))
		sePairBytes(t, d, []byte("ok"))
		c.Close()
		d.Close()
		y, v := b.open(t)
		b.batch.drain()
		select {
		case <-a.batch.done:
			t.Fatal("premature exit")
		default:
		}
		sePairExchange(t, y, v, 63)
		sePairExchange(t, x, u, 3)
		seWait(t, a.batch, a.target)
		seWait(t, b.batch, b.target)
	}
}
func TestSEPairOneBlocked(t *testing.T) {
	seSingleCore(t)
	a, b := sePairFixture(t)
	x, u := a.open(t)
	y, v := b.open(t)
	body := bytes.Repeat([]byte{11, 85, 40, 36}, 820000)
	done := make(chan error, 1)
	go func() {
		n, e := u.Write(body)
		if e == nil && n != len(body) {
			e = io.ErrShortWrite
		}
		done <- e
	}()
	if _, e := x.Write([]byte("ready")); e != nil {
		t.Fatal(e)
	}
	sePairBytes(t, u, []byte("ready"))
	sePairExchange(t, y, v, 198)
	a.batch.drain()
	sePairBytes(t, x, body)
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	sePairExchange(t, x, u, 4)
	b.batch.drain()
	seWait(t, a.batch, a.target)
}
func TestSEPairCollision(t *testing.T) {
	seSingleCore(t)
	a, b := sePairFixture(t)
	x, u := a.open(t)
	a.batch.mu.Lock()
	a.batch.serial = uint64(len(a.batch.cells))
	a.batch.mu.Unlock()
	y, v := b.open(t)
	sePairExchange(t, y, v, 63)
	sePairExchange(t, x, u, 3)
	b.batch.drain()
	seWait(t, a.batch, a.target)
}
func TestSEPairGenerations(t *testing.T) {
	seSingleCore(t)
	a, b := sePairFixture(t)
	x, u := a.open(t)
	z, v := b.open(t)
	a.batch.drain()
	b.batch.drain()
	c, d := sePairFixture(t)
	y, p := d.open(t)
	if a.batch.seRelayCore == d.batch.seRelayCore || a.batch.ep == d.batch.ep {
		t.Fatal("generation reused")
	}
	sePairExchange(t, z, v, 119)
	sePairExchange(t, y, p, 61)
	c.batch.drain()
	d.batch.drain()
	seWait(t, d.batch, d.target)
	sePairExchange(t, x, u, 41)
	seWait(t, a.batch, a.target)
	if b.target.getNumConns() != 0 {
		t.Fatal("other target count")
	}
}
