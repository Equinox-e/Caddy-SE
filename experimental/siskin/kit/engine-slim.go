//go:build linux && amd64 && se_ready && se_nonblocking

package l4proxy

import (
	"errors"
	"io"
	"net"
	"os"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"

	"github.com/mholt/caddy-l4/layer4"
	"github.com/mholt/caddy-l4/modules/l4proxyprotocol"
	"github.com/pires/go-proxyproto"
	"go.uber.org/zap"
	"golang.org/x/sys/unix"
)

// seBatch is restricted to a single static Unix stream behind an exclusive
// TCP route. Keep the existing selector and the same PROXY header encoder.
// defers and match-buffer recycling remain owned by the L4 server.
type seBatch struct {
	path   string
	worker *os.File
	ready  syscall.RawConn
	wake   int
	log    *zap.Logger
	done   chan struct{}
	mu     sync.Mutex
	closed bool
	serial uint64
	conns  map[uint64]*seFlow
}

type seFlow struct {
	id        uint64
	target    *peer
	down      int // owns a CLOEXEC duplicate on successful admission
	up        int // sole owner of this nonblocking fd, no net.Conn wraps it
	interests [2]uint32
	eof       [2]bool
	pending   [2][]byte // indexed by source, not destination
}

func (h *Handler) prepareBatch() {
	if h.streams == nil || h.proxyProtocolVersion != 2 || h.HealthChecks != nil || !h.SEStaticTerminal() || h.LoadBalancing.TryDuration != 0 {
		return
	}
	u := h.Upstreams[0]
	if u.MaxConnections != 0 || len(u.LocalAddrs) != 0 || len(u.Dial) != 1 || strings.ContainsAny(u.Dial[0], "{}\x00") {
		return
	}
	a := u.peers[0].address
	if a.Network != "unix" || !strings.HasPrefix(a.Host, "/") || len(a.Host) >= 108 {
		return
	}
	b, e := newSEBatch(a.Host, h.logger)
	if e == nil {
		h.batch = b
	} else {
		h.logger.Warn("using the ordinary Unix relay", zap.Error(e))
	}
}

func newSEBatch(path string, log *zap.Logger) (*seBatch, error) {
	ep, e := unix.EpollCreate1(unix.EPOLL_CLOEXEC)
	if e != nil {
		return nil, e
	}
	if e = unix.SetNonblock(ep, true); e != nil {
		unix.Close(ep)
		return nil, e
	}
	f := os.NewFile(uintptr(ep), "se-local-relay")
	if f == nil {
		unix.Close(ep)
		return nil, errors.New("cannot wrap epoll fd")
	}
	if e = f.SetReadDeadline(time.Time{}); e != nil {
		f.Close()
		return nil, e
	}
	poll, e := f.SyscallConn()
	if e != nil {
		f.Close()
		return nil, e
	}
	wake, e := unix.Eventfd(0, unix.EFD_NONBLOCK|unix.EFD_CLOEXEC)
	if e != nil {
		f.Close()
		return nil, e
	}
	if e = unix.EpollCtl(ep, unix.EPOLL_CTL_ADD, wake, &unix.EpollEvent{Events: unix.EPOLLIN}); e != nil {
		unix.Close(wake)
		f.Close()
		return nil, e
	}
	b := &seBatch{worker: f, ready: poll, wake: wake, log: log, path: path, conns: make(map[uint64]*seFlow), done: make(chan struct{})}
	go b.run()
	return b, nil
}

// When this returns false there is no connection to the upstream and no
// byte has been consumed or sent. Once connected, ownership is irrevocable.
func (b *seBatch) try(cx *layer4.Connection, u *Upstream) (bool, error) {
	if !cx.SECanDelegate() {
		return false, nil
	}
	down, ok := cx.Conn.(*net.TCPConn)
	if !ok {
		return false, nil
	}
	c := l4proxyprotocol.GetConn(cx)
	h := proxyproto.HeaderProxyFromAddrs(2, c.RemoteAddr(), c.LocalAddr())
	if h == nil {
		return false, nil
	}
	h.Command = proxyproto.PROXY
	hdr, e := h.Format()
	if e != nil {
		return false, nil
	}
	used, e := b.open(down, u.peers[0], hdr, cx.SEUnixPrefix())
	if used && e == nil {
		cx.SEDelegated()
	}
	return used, e
}

// Header plus prefix are written from their existing storage. The sender
// owns only a copy of the unsent tail when backpressure interrupts admission.
func seFirst(fd int, h, p []byte) ([]byte, error) {
	if len(h) == 0 || len(h)+len(p) > len(relayBlock{}) {
		return nil, io.ErrShortBuffer
	}
	n, e := unix.SendmsgBuffers(fd, [][]byte{h, p}, nil, nil, unix.MSG_NOSIGNAL|unix.MSG_DONTWAIT)
	for e == unix.EINTR {
		n, e = unix.SendmsgBuffers(fd, [][]byte{h, p}, nil, nil, unix.MSG_NOSIGNAL|unix.MSG_DONTWAIT)
	}
	if e == unix.EAGAIN {
		n = 0
	} else if e != nil {
		return nil, e
	} else if n <= 0 || n > len(h)+len(p) {
		return nil, io.ErrShortWrite
	}
	if n == len(h)+len(p) {
		return nil, nil
	}
	return seTail(h, p, n), nil
}

func seTail(h, p []byte, n int) []byte {
	q := make([]byte, 0, len(h)+len(p)-n)
	if n < len(h) {
		q = append(q, h[n:]...)
		n = 0
	} else {
		n -= len(h)
	}
	return append(q, p[n:]...)
}

func (b *seBatch) open(down *net.TCPConn, target *peer, h, p []byte) (bool, error) {
	r, e := down.SyscallConn()
	if e != nil {
		return false, nil
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.closed || b.serial == ^uint64(0)>>1 {
		return false, nil
	}
	// Duplicate before dialing. The Go socket stays valid on every early
	// return. Closing the original after admission removes the redundant
	// runtime netpoll registration for this long-lived TCP stream.
	var dupErr error
	fd := -1
	if e = r.Control(func(x uintptr) {
		fd, dupErr = unix.FcntlInt(x, unix.F_DUPFD_CLOEXEC, 0)
	}); e != nil || dupErr != nil {
		return false, nil
	}
	committed := false
	defer func() {
		if !committed {
			_ = unix.Close(fd)
		}
	}()
	up, e := unix.Socket(unix.AF_UNIX, unix.SOCK_STREAM|unix.SOCK_CLOEXEC|unix.SOCK_NONBLOCK, 0)
	if e != nil {
		return false, nil
	}
	if e = unix.Connect(up, &unix.SockaddrUnix{Name: b.path}); e != nil {
		unix.Close(up)
		return false, nil
	}
	f := &seFlow{target: target, down: fd, up: up}
	if e = target.countConn(1); e != nil {
		unix.Close(up)
		return true, e
	}
	b.serial++
	f.id = b.serial
	f.pending[0], e = seFirst(up, h, p)
	if e == nil {
		e = f.sync(int(b.worker.Fd()), fd)
	}
	if e != nil {
		unix.Close(up)
		_ = target.countConn(-1)
		return true, e
	}
	committed = true
	_ = down.Close()
	b.conns[f.id] = f
	return true, nil
}

func (f *seFlow) sync(ep, down int) error {
	for i, fd := range [2]int{down, f.up} {
		var mask uint32
		if !f.eof[i] && f.pending[i] == nil {
			mask |= unix.EPOLLIN
		}
		if f.pending[1-i] != nil {
			mask |= unix.EPOLLOUT
		}
		if mask == f.interests[i] {
			continue
		}
		op := unix.EPOLL_CTL_MOD
		if mask == 0 {
			op = unix.EPOLL_CTL_DEL
		} else if f.interests[i] == 0 {
			op = unix.EPOLL_CTL_ADD
		}
		// Never identify a flow by an fd. Events can outlive close and fd reuse.
		v := f.id<<1 | uint64(i)
		ev := unix.EpollEvent{Fd: int32(v), Pad: int32(v >> 32), Events: mask}
		if e := unix.EpollCtl(ep, op, fd, &ev); e != nil {
			return e
		}
		f.interests[i] = mask
	}
	return nil
}

func (f *seFlow) stop(i, fd int, e error, l *zap.Logger) {
	if f.eof[i] {
		return
	}
	if i == 1 && !f.eof[0] && e != nil {
		l.Error("upstream connection", zap.Error(e))
	}
	f.eof[i] = true
	f.pending[i] = nil
	_ = unix.Shutdown(fd, unix.SHUT_WR)
}

func seSend(fd int, p []byte) (int, error) {
	for {
		n, _, e := syscall.RawSyscall6(unix.SYS_SENDTO, uintptr(fd), uintptr(unsafe.Pointer(unsafe.SliceData(p))), uintptr(len(p)), unix.MSG_DONTWAIT|unix.MSG_NOSIGNAL, 0, 0)
		switch e {
		case unix.EINTR:
			continue
		case unix.EAGAIN:
			return 0, nil
		case 0:
			if n == 0 {
				return 0, io.ErrShortWrite
			}
			return int(n), nil
		default:
			return 0, e
		}
	}
}

// One bounded receive per ready socket. Level triggering makes short reads
// sufficient without an extra speculative recv on every idle connection.
func (f *seFlow) step(ep, down, i int, events uint32, buf []byte, log *zap.Logger) (bool, error) {
	const issue = unix.EPOLLHUP | unix.EPOLLERR
	fd := [2]int{down, f.up}
	j := 1 - i
	if q := f.pending[j]; q != nil && events&(unix.EPOLLOUT|issue) != 0 {
		n, e := seSend(fd[i], q)
		switch {
		case e != nil:
			f.stop(j, fd[i], e, log)
		case n == len(q):
			f.pending[j] = nil
		default:
			f.pending[j] = q[n:]
		}
	}
	if events&(unix.EPOLLIN|issue) != 0 && !f.eof[i] && f.pending[i] == nil {
		n, e := readyRead(uintptr(fd[i]), buf)
		for e == unix.EINTR {
			n, e = readyRead(uintptr(fd[i]), buf)
		}
		switch {
		case e == unix.EAGAIN:
		case e != nil || n == 0:
			f.stop(i, fd[j], e, log)
		default:
			m, e := seSend(fd[j], buf[:n])
			if e != nil {
				f.stop(i, fd[j], e, log)
			} else if m < n {
				f.pending[i] = append([]byte(nil), buf[m:n]...)
			}
		}
	}
	if f.eof[0] && f.eof[1] {
		return false, nil
	}
	return true, f.sync(ep, down)
}

func (b *seBatch) drain() {
	b.mu.Lock()
	defer b.mu.Unlock()
	if b.closed {
		return
	}
	b.closed = true
	word := [8]byte{1}
	for {
		if _, e := unix.Write(b.wake, word[:]); e != unix.EINTR {
			break
		}
	}
}
func (f *seFlow) finish() {
	_ = unix.Close(f.down)
	_ = unix.Close(f.up)
	_ = f.target.countConn(-1)
}
func (b *seBatch) run() {
	defer close(b.done)
	defer func() {
		b.mu.Lock()
		b.closed = true
		left := b.conns
		b.conns = nil
		_ = unix.Close(b.wake)
		_ = b.worker.Close()
		b.mu.Unlock()
		for _, f := range left {
			f.finish()
		}
	}()
	var ev [64]unix.EpollEvent
	var n int
	var err error
	var block *relayBlock
	poll := func(fd uintptr) bool {
		for {
			k, _, e := syscall.RawSyscall6(unix.SYS_EPOLL_WAIT, fd, uintptr(unsafe.Pointer(&ev[0])), uintptr(len(ev)), 0, 0, 0)
			if e == unix.EINTR {
				continue
			}
			if e != 0 {
				err = e
				return true
			}
			n = int(k)
			return n != 0
		}
	}
	ep := int(b.worker.Fd())
	for {
		if e := b.ready.Read(poll); e != nil {
			err = e
		}
		if err != nil {
			b.log.Error("Unix relay poll", zap.Error(err))
			return
		}
		for _, event := range ev[:n] {
			v := uint64(uint32(event.Fd)) | uint64(uint32(event.Pad))<<32
			if v == 0 {
				var word [8]byte
				_, _ = unix.Read(b.wake, word[:])
				continue
			}
			b.mu.Lock()
			f := b.conns[v>>1]
			b.mu.Unlock()
			if f == nil {
				continue
			}
			if block == nil {
				block = new(relayBlock)
			}
			more, problem := f.step(ep, f.down, int(v&1), event.Events, block[:], b.log)
			if !more || problem != nil {
				b.mu.Lock()
				delete(b.conns, f.id)
				b.mu.Unlock()
				f.finish()
				if problem != nil {
					b.log.Error("Unix relay", zap.Error(problem))
				}
			}
		}
		b.mu.Lock()
		stop := b.closed && len(b.conns) == 0
		b.mu.Unlock()
		if stop {
			return
		}
	}
}
