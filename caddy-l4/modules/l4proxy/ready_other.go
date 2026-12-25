//go:build !linux || !se_ready

package l4proxy

import (
	"github.com/mholt/caddy-l4/layer4"
	"net"
)

func (*Handler) tryReadyRelay(*layer4.Connection, []net.Conn) bool { return false }
