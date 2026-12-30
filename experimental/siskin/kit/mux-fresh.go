//go:build linux && amd64 && se_ready && se_nonblocking

package l4proxy

import (
	"io"
	"net"
	"sync"
	"sync/atomic"
	"syscall"
	"unsafe"

	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
	"golang.org/x/sys/unix"
)

// The last direction to finish releases a flow. There is no second poller,
// event queue, wake fd or relay goroutine waiting for the two I/O workers.
type streamLoop struct {
	mu        sync.Mutex
	live      int
	drainOnly bool
	done      chan struct{}
	log       *zap.Logger
}

type streamFlow struct {
	parent *streamLoop
	peer   *peer
	sock   [2]readyStream
	raw    [2]syscall.RawConn
	closed atomic.Uint32
}

func (h *Handler) SEStreamTerminal() {}

func (h *Handler) delegate(cx *layer4.Connection, upstream *Upstream, conns []net.Conn) bool {
	if !cx.SECanDelegate() || len(conns) != 1 || len(upstream.peers) != 1 || upstream.TLS != nil || h.NeedsUnreadTCP() {
		return false
	}
	down, ok := cx.Conn.(*net.TCPConn)
	if !ok {
		return false
	}
	up, ok := conns[0].(*net.UnixConn)
	if !ok || up.RemoteAddr().Network() != "unix" {
		return false
	}
	if !h.streams.admit(cx, down, up, upstream.peers[0]) {
		return false
	}
	cx.SEDelegated()
	return true
}

func newStreamLoop(log *zap.Logger) (*streamLoop, error) {
	return &streamLoop{log: log, done: make(chan struct{})}, nil
}

func (l *streamLoop) drain() {
	l.mu.Lock()
	defer l.mu.Unlock()
	if l.drainOnly {
		return
	}
	l.drainOnly = true
	if l.live == 0 {
		close(l.done)
	}
}

type introWriter struct{ raw syscall.RawConn }

func (w introWriter) Write(p []byte) (int, error) {
	var n int
	var e error
	err := w.raw.Control(func(fd uintptr) {
		for {
			k, _, errno := syscall.RawSyscall6(unix.SYS_SENDTO, fd, uintptr(unsafe.Pointer(unsafe.SliceData(p))), uintptr(len(p)), unix.MSG_DONTWAIT|unix.MSG_NOSIGNAL, 0, 0)
			if errno == unix.EINTR {
				continue
			}
			if errno != 0 {
				e = errno
				return
			}
			n = int(k)
			if n != len(p) {
				e = io.ErrShortWrite
			}
			return
		}
	})
	if err != nil {
		return 0, err
	}
	return n, e
}

func (l *streamLoop) admit(cx *layer4.Connection, down *net.TCPConn, up *net.UnixConn, p *peer) bool {
	d, err := down.SyscallConn()
	if err != nil {
		return false
	}
	u, err := up.SyscallConn()
	if err != nil {
		return false
	}
	// A partial prefix is recoverable. The fallback resumes at cx.offset.
	if e := cx.WritePrefetchedStream(introWriter{u}); e != nil {
		return false
	}
	l.mu.Lock()
	if l.drainOnly {
		l.mu.Unlock()
		return false
	}
	l.live++
	l.mu.Unlock()
	f := &streamFlow{parent: l, peer: p, sock: [2]readyStream{down, up}, raw: [2]syscall.RawConn{d, u}}
	go f.transfer(1)
	go f.transfer(0)
	return true
}

func (f *streamFlow) transfer(src int) {
	dst := 1 - src
	l := f.parent
	err := readyCopy(readyDestination(f.sock[dst], f.raw[dst]), f.raw[src], func(uint64) {}, src == 0)
	if src == 1 && err != nil && f.closed.Load() == 0 {
		l.log.Error("upstream connection", zap.Error(err))
	}
	_ = f.sock[dst].CloseWrite()
	if f.closed.Add(1) != 2 {
		return
	}
	_ = f.sock[0].Close()
	_ = f.sock[1].Close()
	_ = f.peer.countConn(-1)
	l.mu.Lock()
	l.live--
	if l.live == 0 && l.drainOnly {
		close(l.done)
	}
	l.mu.Unlock()
}
