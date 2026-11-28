//go:build linux

package l4proxy

import (
	"golang.org/x/sys/unix"
	"net"
)

// Tiny receive buffers can exhaust sockmap forwarding in the native pressure
// reproducer. Leave their size and autotuning unchanged and use the Go relay.
func kernelReceiveWindowSafe(conn *net.TCPConn) bool {
	raw, err := conn.SyscallConn()
	if err != nil {
		return false
	}
	size := 0
	outer := raw.Control(func(fd uintptr) { size, err = unix.GetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_RCVBUF) })
	return outer == nil && err == nil && size >= 131072
}
