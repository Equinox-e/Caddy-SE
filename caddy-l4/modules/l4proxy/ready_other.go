//go:build !linux || !se_ready

package l4proxy

import (
	"io"
	"net"

	"github.com/mholt/caddy-l4/layer4"
)

func headerDestination(c net.Conn) io.Writer { return c }

func (*Handler) tryReadyRelay(*layer4.Connection, []net.Conn) bool { return false }
