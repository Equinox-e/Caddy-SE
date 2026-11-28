//go:build !linux

package l4proxy

import (
	"fmt"

	"github.com/mholt/caddy-l4/layer4"
)

const fdHandoffSupported = false

func (*Handler) handoffFD(*layer4.Connection) error {
	return fmt.Errorf("fd_handoff_socket requires Linux")
}
