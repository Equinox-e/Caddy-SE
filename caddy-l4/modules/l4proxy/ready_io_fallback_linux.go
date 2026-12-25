//go:build linux && se_ready && (!amd64 || !se_nonblocking || race || asan || msan)

package l4proxy

import (
	"io"
	"syscall"

	"golang.org/x/sys/unix"
)

func readyRead(fd uintptr, b []byte) (int, error)                   { return unix.Read(int(fd), b) }
func readyDestination(dst readyStream, _ syscall.RawConn) io.Writer { return dst }
