//go:build linux && se_ready

package l4proxy

import (
	"io"
	"net"
	"sync/atomic"
	"syscall"

	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
	"golang.org/x/sys/unix"
)

// Cache at most 128 KiB across all listeners. A reader returns its scratch
// buffer before parking in netpoll. Backpressure on a write retains at most
// one chunk per direction and never blocks another reader from borrowing.
type relayBlock [32 << 10]byte

var freeRelayBlocks = make(chan *relayBlock, 4)

func releaseBlock(p *relayBlock) {
	select {
	case freeRelayBlocks <- p:
	default:
	}
}

type readyStream interface {
	net.Conn
	syscall.Conn
	CloseWrite() error
}

// Accept only unwrapped streams. Unix datagrams and SOCK_SEQPACKET
// preserve message boundaries and must use the existing packet path.
func relayStream(c net.Conn) (readyStream, bool) {
	switch c := c.(type) {
	case *net.TCPConn:
		return c, true
	case *net.UnixConn:
		if a, ok := c.RemoteAddr().(*net.UnixAddr); ok && a != nil && a.Net == "unix" {
			return c, true
		}
	}
	return nil, false
}

// Only unwrapped stream sockets are eligible. Preserve the error and retry
// semantics of dialPeers: never send application data until dialing succeeds.
func headerDestination(c net.Conn) io.Writer {
	if s, ok := relayStream(c); ok {
		if raw, err := s.SyscallConn(); err == nil {
			return readyDestination(s, raw)
		}
	}
	return c
}

func readyCopy(dst io.Writer, src syscall.RawConn, count func(uint64), countRead bool) error {
	var block *relayBlock
	var n int
	var readErr error
	read := func(fd uintptr) bool {
		select {
		case block = <-freeRelayBlocks:
		default:
			block = new(relayBlock)
		}
		for {
			n, readErr = readyRead(fd, block[:])
			if readErr != unix.EINTR {
				break
			}
		}
		if n <= 0 {
			releaseBlock(block)
			block = nil
		}
		return readErr != unix.EAGAIN
	}
	for {
		if err := src.Read(read); err != nil {
			return err
		}
		if readErr != nil || n == 0 {
			return readErr
		}
		if countRead {
			count(uint64(n))
		}
		wrote, err := dst.Write(block[:n])
		releaseBlock(block)
		block = nil
		if !countRead {
			count(uint64(wrote))
		}
		if err != nil {
			return err
		}
		if wrote != n {
			return io.ErrShortWrite
		}
	}
}

func (h *Handler) tryReadyRelay(cx *layer4.Connection, peers []net.Conn) bool {
	if len(peers) != 1 || h.KernelBidir || cx.KernelPeekReady() {
		return false
	}
	down, ok := cx.Conn.(*net.TCPConn)
	if !ok {
		return false
	}
	up, ok := relayStream(peers[0])
	if !ok {
		return false
	}
	in, err := down.SyscallConn()
	if err != nil {
		return false
	}
	out, err := up.SyscallConn()
	if err != nil {
		return false
	}
	if err = cx.FinishKernelPeek(); err != nil {
		return true
	}

	// The upstream may speak first. Keep both directions live while replaying
	// the matched bytes directly from the layer4 buffer exactly once.
	var sent atomic.Bool
	done := make(chan struct{})
	go func() {
		defer close(done)
		if e := readyCopy(readyDestination(down, in), out, cx.RecordKernelWritten, false); e != nil && !sent.Load() {
			h.logger.Error("upstream connection", zap.Error(e))
		}
		_ = down.CloseWrite()
	}()
	dst := readyDestination(up, out)
	if err = cx.WritePrefetchedStream(dst); err == nil {
		_ = readyCopy(dst, in, cx.RecordKernelRead, true)
	}
	sent.Store(true)
	_ = up.CloseWrite()
	<-done
	return true
}
