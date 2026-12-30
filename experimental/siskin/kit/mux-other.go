//go:build !linux || !amd64 || !se_ready || !se_nonblocking

package l4proxy

import (
	"net"

	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
)

// This experimental relay is restricted to the tested Linux build.
type streamLoop struct{}

func newStreamLoop(*zap.Logger) (*streamLoop, error)                     { return nil, nil }
func (*streamLoop) drain()                                               {}
func (*Handler) delegate(*layer4.Connection, *Upstream, []net.Conn) bool { return false }
