//go:build !linux

package l4proxy

import (
	"github.com/mholt/caddy-l4/layer4"
	"net"
)

func (h *Handler) tryKernelBidir(*layer4.Connection, []net.Conn) bool { return false }
