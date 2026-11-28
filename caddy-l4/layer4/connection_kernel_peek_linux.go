//go:build linux

package layer4

import (
	"errors"
	"golang.org/x/sys/unix"
	"io"
	"net"
	"os"
	"sync/atomic"
)

// Legacy explicit override. FD routes enable peek automatically before matching.
func kernelPeekEnabled(conn net.Conn) bool {
	_, ok := conn.(*net.TCPConn)
	return ok && os.Getenv("CADDY_KERNEL_PEEK") == "1"
}

func (cx *Connection) enableAutomaticKernelPeek() {
	if os.Getenv("CADDY_KERNEL_PEEK") == "0" {
		return
	}
	_, rawTCP := cx.Conn.(*net.TCPConn)
	if rawTCP && len(cx.buf) == 0 && atomic.LoadUint64(&cx.bytesRead) == 0 {
		cx.kernelPeekMode = true
	}
}

func (cx *Connection) prefetchKernelPeek() error {
	tcp, ok := cx.Conn.(*net.TCPConn)
	if !ok {
		return errors.New("kernel peek requires raw TCP")
	}
	if len(cx.buf) >= MaxMatchingBytes {
		return ErrMatchingBufferFull
	}
	wanted := min(len(cx.buf)+prefetchChunkSize, MaxMatchingBytes)
	scratch := make([]byte, wanted)
	raw, err := tcp.SyscallConn()
	if err != nil {
		return err
	}
	count := 0
	outer := raw.Read(func(fd uintptr) bool {
		count, _, err = unix.Recvfrom(int(fd), scratch, unix.MSG_PEEK|unix.MSG_DONTWAIT)
		if err == unix.EAGAIN || err == unix.EINTR {
			return false
		}
		if err != nil {
			return true
		}
		if count > len(cx.buf) {
			return true
		}
		info, ie := unix.GetsockoptTCPInfo(int(fd), unix.IPPROTO_TCP, unix.TCP_INFO)
		if ie != nil {
			err = ie
			return true
		}
		if count == 0 || info.State == 8 || info.State == 7 {
			err = io.EOF
			return true
		}
		return false // wait for the next edge, retaining the cumulative prefix
	})
	if outer != nil {
		return outer
	}
	if err != nil {
		return err
	}
	added := count - len(cx.buf)
	cx.buf = append(cx.buf, scratch[len(cx.buf):count]...)
	cx.kernelPeeked = count
	atomic.AddUint64(&cx.bytesRead, uint64(added))
	return nil
}

// FinishKernelPeek is used before ordinary buffered replay. The bytes were
// already accounted during prefetch, so consuming them must not count twice.
func (cx *Connection) FinishKernelPeek() error {
	if !cx.kernelPeekMode {
		return nil
	}
	scratch := make([]byte, prefetchChunkSize)
	for cx.kernelPeeked > 0 {
		n, err := cx.Conn.Read(scratch[:min(cx.kernelPeeked, len(scratch))])
		cx.kernelPeeked -= n
		if err != nil {
			return err
		}
		if n == 0 {
			return io.ErrNoProgress
		}
	}
	cx.kernelPeekMode = false
	return nil
}

func (cx *Connection) KernelPeekReady() bool {
	return cx.kernelPeekMode && cx.kernelPeeked == len(cx.buf) && cx.offset == 0 && !cx.matching
}

// TakeKernelPeek transfers ownership of the unread kernel queue to the relay.
// The caller must attach its bidirectional maps before calling this method.
func (cx *Connection) TakeKernelPeek() (uint64, error) {
	if !cx.KernelPeekReady() {
		return 0, errors.New("kernel peek buffer not at routing boundary")
	}
	prefetched := uint64(cx.kernelPeeked)
	cx.buf = cx.buf[:0]
	cx.offset = 0
	cx.kernelPeeked = 0
	cx.kernelPeekMode = false
	return prefetched, nil
}
