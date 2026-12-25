//go:build linux && se_ready

package layer4

import (
	"errors"
	"io"
)

// WritePrefetchedStream forwards buffered input once, without an intermediate
// copy or another socket read. Prefetch has already accounted for these bytes.
// Call only after matching, before starting to read the unwrapped stream.
func (cx *Connection) WritePrefetchedStream(dst io.Writer) error {
	if cx.matching || cx.isPacketConn || cx.KernelPeekReady() {
		return errors.New("layer4: cannot forward prefetched stream in this state")
	}
	pending := cx.MatchingBytes()
	if len(pending) == 0 {
		return nil
	}
	n, err := dst.Write(pending)
	if n < 0 || n > len(pending) {
		return io.ErrShortWrite
	}
	cx.offset += n
	if cx.offset == len(cx.buf) {
		cx.offset = 0
		cx.buf = cx.buf[:0]
	} else if err == nil {
		return io.ErrShortWrite
	}
	return err
}
