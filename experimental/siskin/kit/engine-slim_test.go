//go:build linux && amd64 && se_ready && se_nonblocking

package l4proxy

import (
	"bytes"
	"io"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"go.uber.org/zap"
	"golang.org/x/sys/unix"
)

func seFixture(t *testing.T) (*seBatch, *peer, *net.UnixListener) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "origin")
	ln, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	b, e := newSEBatch(path, zap.NewNop())
	if e != nil {
		ln.Close()
		t.Fatal(e)
	}
	t.Cleanup(func() { ln.Close(); b.drain() })
	return b, new(peer), ln
}
func seAdmit(t *testing.T, b *seBatch, p *peer, l *net.UnixListener) (*net.TCPConn, *net.UnixConn) {
	t.Helper()
	c, d := fastPair(t)
	d.SetWriteBuffer(2048)
	c.SetDeadline(time.Now().Add(8 * time.Second))
	header := []byte("intro-")
	pre := []byte("first-")
	used, e := b.open(d, p, header, pre)
	if !used || e != nil {
		t.Fatal("admission", used, e)
	}
	clear(header)
	clear(pre)
	l.SetDeadline(time.Now().Add(time.Second))
	u, e := l.AcceptUnix()
	if e != nil {
		t.Fatal(e)
	}
	t.Cleanup(func() { u.Close() })
	u.SetDeadline(time.Now().Add(8 * time.Second))
	return c, u
}
func seWait(t *testing.T, b *seBatch, p *peer) {
	t.Helper()
	b.drain()
	b.drain()
	select {
	case <-b.done:
	case <-time.After(4 * time.Second):
		t.Fatal("relay did not finish")
	}
	if p.getNumConns() != 0 {
		t.Fatal("peer count", p.getNumConns())
	}
}

func TestSEBatchPrefix(t *testing.T) {
	for _, n := range []int{0, 1, 128, 16384} {
		h := []byte("header")
		p := bytes.Repeat([]byte{111}, n)
		original := append(bytes.Clone(h), p...)
		for i := 0; i <= len(original); i += 1 + i/25 {
			if !bytes.Equal(seTail(h, p, i), original[i:]) {
				t.Fatal(n, i)
			}
		}
	}
	pair, e := unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM|unix.SOCK_NONBLOCK|unix.SOCK_CLOEXEC, 0)
	if e != nil {
		t.Fatal(e)
	}
	defer unix.Close(pair[0])
	defer unix.Close(pair[1])
	if e = unix.SetsockoptInt(pair[0], unix.SOL_SOCKET, unix.SO_SNDBUF, 1024); e != nil {
		t.Fatal(e)
	}
	h := []byte("first")
	p := bytes.Repeat([]byte{219}, 16384)
	q, e := seFirst(pair[0], h, p)
	if e != nil || len(q) == 0 {
		t.Fatal("short send", len(q), e)
	}
	blocked, e := seFirst(pair[0], h, p)
	if e != nil || len(blocked) != len(h)+len(p) {
		t.Fatal("expected blocked write", len(blocked), e)
	}
	want := append(bytes.Clone(h), p...)
	clear(h)
	clear(p)
	buf := make([]byte, len(want))
	k, e := unix.Read(pair[1], buf)
	if e != nil || !bytes.Equal(append(buf[:k], q...), want) || !bytes.Equal(blocked, want) {
		t.Fatal(k, len(q), e)
	}
}

func TestSEBatchConcurrentDrain(t *testing.T) {
	b, p, l := seFixture(t)
	c, u := seAdmit(t, b, p, l)
	b.drain()
	select {
	case <-b.done:
		t.Fatal("premature stop")
	default:
	}
	_, later := fastPair(t)
	if used, e := b.open(later, p, []byte("x"), nil); e != nil || used {
		t.Fatal("relay accepted while draining")
	}
	a1 := bytes.Repeat([]byte("d1-abc"), 500001)
	a2 := bytes.Repeat([]byte("d2-cba"), 477777)
	ch := make(chan error, 4)
	write := func(s readyStream, a []byte) {
		_, e := s.Write(a)
		if e == nil {
			e = s.CloseWrite()
		}
		ch <- e
	}
	read := func(s readyStream, want []byte) {
		got, e := io.ReadAll(s)
		if e == nil && !bytes.Equal(got, want) {
			e = io.ErrUnexpectedEOF
		}
		ch <- e
	}
	go write(c, a1)
	go write(u, a2)
	time.Sleep(30 * time.Millisecond)
	go read(c, a2)
	go read(u, append([]byte("intro-first-"), a1...))
	for range 4 {
		if e := <-ch; e != nil {
			t.Fatal(e)
		}
	}
	seWait(t, b, p)
}

func TestSEBatchHalfClose(t *testing.T) {
	b, p, l := seFixture(t)
	c, u := seAdmit(t, b, p, l)
	data := bytes.Repeat([]byte("firstData"), 530133)
	ch := make(chan error, 1)
	go func() {
		_, e := c.Write(data)
		if e == nil {
			e = c.CloseWrite()
		}
		ch <- e
	}()
	time.Sleep(15 * time.Millisecond)
	if _, e := u.Write([]byte("reply")); e != nil {
		t.Fatal(e)
	}
	if e := u.CloseWrite(); e != nil {
		t.Fatal(e)
	}
	if v, e := io.ReadAll(c); e != nil || string(v) != "reply" {
		t.Fatal("reverse delayed", len(v), e)
	}
	if v, e := io.ReadAll(u); e != nil || !bytes.Equal(v, append([]byte("intro-first-"), data...)) {
		t.Fatal(len(v), e)
	}
	if e := <-ch; e != nil {
		t.Fatal(e)
	}
	seWait(t, b, p)
}

func TestSEBatchReuse(t *testing.T) {
	b, p, l := seFixture(t)
	for i := range 160 {
		c, u := seAdmit(t, b, p, l)
		if i%4 == 0 {
			c.SetLinger(0)
			c.Write([]byte("closed"))
			u.Write([]byte("cancel"))
			c.Close()
			u.Close()
			continue
		}
		msg := []byte{byte(i), byte(i ^ 34), 44, 10}
		if _, e := c.Write(msg); e != nil {
			t.Fatal(e)
		}
		c.CloseWrite()
		v, e := io.ReadAll(u)
		if e != nil || !bytes.Equal(v, append([]byte("intro-first-"), msg...)) {
			t.Fatal(i, len(v), e)
		}
		if _, e = u.Write(msg); e != nil {
			t.Fatal(e)
		}
		u.CloseWrite()
		v, e = io.ReadAll(c)
		if e != nil || !bytes.Equal(v, msg) {
			t.Fatal(i, len(v), e)
		}
		u.Close()
		c.Close()
	}
	seWait(t, b, p)
}
func TestSEBatchUnavailable(t *testing.T) {
	b, p, l := seFixture(t)
	l.Close()
	_, d := fastPair(t)
	if used, e := b.open(d, p, []byte("test"), nil); used || e != nil {
		t.Fatal(used, e)
	}
	seWait(t, b, p)
}

func TestSEBatchOwnedDescriptor(t *testing.T) {
	b, p, l := seFixture(t)
	c, down := fastPair(t)
	owner, e := down.SyscallConn()
	if e != nil {
		t.Fatal(e)
	}
	used, e := b.open(down, p, []byte("header"), nil)
	if !used || e != nil {
		t.Fatal("not admitted", used, e)
	}
	if err := owner.Control(func(uintptr) {}); err == nil {
		t.Fatal("original descriptor is still open")
	}
	u, e := l.AcceptUnix()
	if e != nil {
		t.Fatal(e)
	}
	defer u.Close()
	buf := make([]byte, 6)
	if _, e = io.ReadFull(u, buf); e != nil || string(buf) != "header" {
		t.Fatal(e)
	}
	b.mu.Lock()
	valid := len(b.conns) == 1
	for _, f := range b.conns {
		for _, fd := range []int{f.down, f.up} {
			flags, e := unix.FcntlInt(uintptr(fd), unix.F_GETFD, 0)
			if e != nil || flags&unix.FD_CLOEXEC == 0 {
				valid = false
			}
			fl, e := unix.FcntlInt(uintptr(fd), unix.F_GETFL, 0)
			if e != nil || fl&unix.O_NONBLOCK == 0 {
				valid = false
			}
		}
	}
	b.mu.Unlock()
	if !valid {
		t.Fatal("incorrect ownership or flags")
	}
	c.Close()
	u.Close()
	seWait(t, b, p)
}

func TestSEBatchFailureDoesNotLeak(t *testing.T) {
	b, p, l := seFixture(t)
	c, down := fastPair(t)
	l.Close()
	count := func() int {
		ds, e := os.ReadDir("/proc/self/fd")
		if e != nil {
			t.Fatal(e)
		}
		return len(ds)
	}
	before := count()
	for range 200 {
		if ok, e := b.open(down, p, []byte("header"), nil); ok || e != nil {
			t.Fatal(ok, e)
		}
	}
	if n := count(); n > before {
		t.Fatal("leaked fds", n, before)
	}
	if _, e := down.Write([]byte("x")); e != nil {
		t.Fatal(e)
	}
	var v [1]byte
	if _, e := io.ReadFull(c, v[:]); e != nil || v[0] != 'x' {
		t.Fatal(e)
	}
	seWait(t, b, p)
}
