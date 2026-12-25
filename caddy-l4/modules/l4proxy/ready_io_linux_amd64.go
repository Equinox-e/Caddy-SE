//go:build linux && amd64 && se_ready && se_nonblocking && !race && !asan && !msan

package l4proxy

import (
	"io"
	"syscall"
	"unsafe"

	"golang.org/x/sys/unix"
)

// RawSyscall6 keeps the Go execution context for the duration of a syscall.
// Restrict it to a single nonblocking stream operation on a bounded chunk.
// MSG_DONTWAIT applies even if some other descriptor changes O_NONBLOCK.
// The fd and byte pointer never escape the RawConn callback.
func readyRead(fd uintptr, buf []byte) (int, error) {
	n, _, e := syscall.RawSyscall6(unix.SYS_RECVFROM, fd, uintptr(unsafe.Pointer(unsafe.SliceData(buf))), uintptr(len(buf)), unix.MSG_DONTWAIT, 0, 0)
	if e != 0 {
		return 0, e
	}
	return int(n), nil
}

// A writer belongs to one relay direction and is used by one goroutine.
// Reuse the callback across chunks. RawConn.Write handles fd lifetime,
// write deadlines, and parking on EAGAIN through the regular Go poller.
type streamWriter struct {
	dst  syscall.RawConn
	poll func(uintptr) bool
	data []byte
	err  error
}

func readyDestination(_ readyStream, dst syscall.RawConn) io.Writer {
	w := &streamWriter{dst: dst}
	w.poll = w.send
	return w
}

// At most one successful send per poll callback. Retry a partial write in
// a fresh RawConn.Write so cancellation and write deadlines apply again.
func (w *streamWriter) send(fd uintptr) bool {
	for {
		n, _, e := syscall.RawSyscall6(unix.SYS_SENDTO, fd, uintptr(unsafe.Pointer(unsafe.SliceData(w.data))), uintptr(len(w.data)), unix.MSG_DONTWAIT|unix.MSG_NOSIGNAL, 0, 0)
		switch e {
		case unix.EINTR:
			continue
		case unix.EAGAIN:
			return false
		case 0:
			if n == 0 {
				w.err = io.ErrShortWrite
			} else {
				w.data = w.data[n:]
			}
		default:
			w.err = e
		}
		return true
	}
}
func (w *streamWriter) Write(b []byte) (int, error) {
	w.data = b
	w.err = nil
	for len(w.data) > 0 {
		if err := w.dst.Write(w.poll); err != nil {
			w.err = err
			break
		}
		if w.err != nil {
			break
		}
	}
	done := len(b) - len(w.data)
	w.data = nil
	return done, w.err
}
