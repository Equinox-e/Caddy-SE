//go:build linux && amd64 && cgo && se_nonblocking

package layer4

import (
	"context"
	"errors"
	"net"
	"os"
	"sync/atomic"
	"syscall"

	"github.com/caddyserver/caddy/v2"
	"golang.org/x/sys/unix"
)

// These are the defaults applied by net.newTCPConn in the pinned Go 1.27.2.
// An accepted TCP socket on Linux inherits them from its listener. TCP_NODELAY
// is still set by Go itself. Do not change fd-based or non-TCP listeners.
var errSEKeepOpt = errors.New("keepalive inheritance unavailable")

func seKeepControl(network, _ string, raw syscall.RawConn) error {
	if network != "tcp" && network != "tcp4" && network != "tcp6" {
		return errSEKeepOpt
	}
	ok := false
	err := raw.Control(func(fd uintptr) {
		for _, o := range [...][3]int{
			{unix.IPPROTO_TCP, unix.TCP_KEEPIDLE, 15},
			{unix.IPPROTO_TCP, unix.TCP_KEEPINTVL, 15},
			{unix.IPPROTO_TCP, unix.TCP_KEEPCNT, 9},
			{unix.SOL_SOCKET, unix.SO_KEEPALIVE, 1},
		} {
			if unix.SetsockoptInt(int(fd), o[0], o[1], o[2]) != nil {
				return
			}
			v, e := unix.GetsockoptInt(int(fd), o[0], o[1])
			if e != nil || v != o[2] {
				return
			}
		}
		ok = true
	})
	if err != nil || !ok {
		return errSEKeepOpt
	}
	return nil
}

func seAppListen(ctx context.Context, addr caddy.NetworkAddress) ([]any, error) {
	return seListenOptions(ctx, addr, os.Getenv("CADDY_SE_EXPERIMENT_INHERIT_KEEPALIVE") == "1", seKeepControl)
}

func seListenOptions(ctx context.Context, addr caddy.NetworkAddress, enabled bool, control func(string, string, syscall.RawConn) error) ([]any, error) {
	if enabled && (addr.Network == "tcp" || addr.Network == "tcp4" || addr.Network == "tcp6") && control != nil {
		// Listen may try plain TCP if the MPTCP Control callback returns an
		// error. Refuse further optimized attempts in the same call: the
		// retry must have the original multipath and keepalive policy.
		var unsupported atomic.Bool
		guarded := func(n, a string, c syscall.RawConn) error {
			if unsupported.Load() {
				return errSEKeepOpt
			}
			err := control(n, a, c)
			if errors.Is(err, errSEKeepOpt) {
				unsupported.Store(true)
			}
			return err
		}
		ln, err := addr.ListenAll(ctx, net.ListenConfig{KeepAlive: -1, Control: guarded})
		// ListenAll closes partial listeners. Retry a stock listener only for
		// option failures, never hide actual bind or cancellation errors.
		if !errors.Is(err, errSEKeepOpt) {
			return ln, err
		}
	}
	return addr.ListenAll(ctx, net.ListenConfig{})
}
