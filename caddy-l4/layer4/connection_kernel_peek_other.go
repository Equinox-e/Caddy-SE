//go:build !linux

package layer4

import (
	"errors"
	"net"
)

func kernelPeekEnabled(net.Conn) bool             { return false }
func (cx *Connection) enableAutomaticKernelPeek() {}
func (cx *Connection) prefetchKernelPeek() error  { return errors.New("kernel peek requires Linux") }
func (cx *Connection) FinishKernelPeek() error    { return nil }
func (cx *Connection) KernelPeekReady() bool      { return false }
func (cx *Connection) TakeKernelPeek() (uint64, error) {
	return 0, errors.New("kernel peek requires Linux")
}
