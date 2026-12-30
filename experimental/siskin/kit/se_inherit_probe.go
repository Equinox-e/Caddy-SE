//go:build linux && amd64 && cgo && se_nonblocking

// Only linked by the test overlay.
package layer4

import (
	"context"
	"github.com/caddyserver/caddy/v2"
	"golang.org/x/sys/unix"
	"net"
	"syscall"
)

func SEKeepProbe(ctx context.Context, addr caddy.NetworkAddress, mode int, calls *int, protos *[]int) ([]any, error) {
	control := func(n, s string, fd syscall.RawConn) error {
		*calls++
		p := -1
		var issue error
		if e := fd.Control(func(x uintptr) { p, issue = unix.GetsockoptInt(int(x), unix.SOL_SOCKET, unix.SO_PROTOCOL) }); e != nil {
			return e
		}
		if issue != nil {
			return issue
		}
		if protos != nil {
			*protos = append(*protos, p)
		}
		if mode == 4 || mode == 2 || (mode == 3 && p == unix.IPPROTO_MPTCP) {
			return errSEKeepOpt
		}
		return seKeepControl(n, s, fd)
	}
	if mode == 4 {
		// Reproduce Go's unguarded callback sequence without ever binding.
		return addr.ListenAll(ctx, net.ListenConfig{KeepAlive: -1, Control: control})
	}
	return seListenOptions(ctx, addr, mode != 0, control)
}
