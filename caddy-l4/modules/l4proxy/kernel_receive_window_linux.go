//go:build linux

package l4proxy

import (
	"fmt"
	"golang.org/x/sys/unix"
	"net"
)

// This experimental floor avoids the receive-window exhaustion reproduced by
// the small-MSS pressure probe. It is a socket limit, not preallocated memory.
// Linux doubles SO_RCVBUF; verify the effective value after unprivileged clamp.
// Setsockopt also disables receive autotuning on adjusted sockets. Full memory,
// WAN and large-stream qualification is required before release.
func prepareKernelReceiveWindow(conn *net.TCPConn) error {
	const requested = 212992
	raw, err := conn.SyscallConn()
	if err != nil {
		return err
	}
	outer := raw.Control(func(fd uintptr) {
		current, e := unix.GetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_RCVBUF)
		if e != nil {
			err = e
			return
		}
		if current >= requested*2 {
			return
		}
		if err = unix.SetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_RCVBUF, requested); err != nil {
			return
		}
		actual, e := unix.GetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_RCVBUF)
		if e != nil {
			err = e
			return
		}
		if actual < requested*2 {
			err = fmt.Errorf("receive-buffer floor clamped: requested effective %d, actual %d", requested*2, actual)
		}
	})
	if outer != nil {
		return outer
	}
	return err
}
