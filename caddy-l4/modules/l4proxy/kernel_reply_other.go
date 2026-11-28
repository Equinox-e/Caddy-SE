//go:build !linux

package l4proxy

import (
	"errors"
	"net"
)

type kernelReplyEngine struct{}

func newKernelReplyEngine() (*kernelReplyEngine, error) {
	return nil, errors.New("kernel_reply requires Linux sockmap support")
}
func (*kernelReplyEngine) Close() {}
func (*kernelReplyEngine) pair(*net.TCPConn, *net.TCPConn) (func() uint64, error) {
	return nil, errors.New("kernel_reply unsupported")
}
func (*kernelReplyEngine) drainReply(*net.TCPConn, *net.TCPConn) error {
	return errors.New("kernel_reply unsupported")
}
