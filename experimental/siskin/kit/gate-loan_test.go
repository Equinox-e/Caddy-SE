//go:build linux && se_ready

package layer4

import (
	"bytes"
	"errors"
	"io"
	"net"
	"testing"
)

type loanWriter struct {
	n   int
	err error
}

func (w loanWriter) Write(b []byte) (int, error) { return w.n, w.err }

func newLoan() *Connection {
	v := bufPool.Get()
	cx := &Connection{Conn: &net.TCPConn{}, buf: append(v.([]byte)[:0], "hello"...)}
	cx.loan = &matchBufferLoan{owner: cx, value: v}
	return cx
}
func TestSELoan(t *testing.T) {
	for _, name := range []string{"direct", "grown", "shared", "wrapped", "short", "failure", "copy", "extern"} {
		t.Run(name, func(t *testing.T) {
			cx := newLoan()
			defer cx.returnMatchBuffer()
			var dst bytes.Buffer
			switch name {
			case "grown":
				cx.buf = append(cx.buf, make([]byte, prefetchChunkSize)...)
			case "wrapped":
				w := cx.Wrap(cx.Conn)
				if !cx.loan.shared || w.loan != nil {
					t.Fatal("aliased loan")
				}
			case "shared":
				_ = cx.MatchingBytes()
			case "short", "failure":
				n := 3
				var e error
				if name == "failure" {
					n = 5
					e = io.ErrClosedPipe
				}
				err := cx.WritePrefetchedStream(loanWriter{n, e})
				if name == "short" && (!errors.Is(err, io.ErrShortWrite) || cx.offset != 3 || string(cx.buf[3:]) != "lo") {
					t.Fatal("short")
				}
				if name == "failure" && !errors.Is(err, io.ErrClosedPipe) {
					t.Fatal(err)
				}
				if cx.loan == nil {
					t.Fatal("returned on error")
				}
				return
			case "copy":
				c := *cx
				if err := c.WritePrefetchedStream(&dst); err != nil || c.loan == nil || cx.loan == nil {
					t.Fatal("copied owner")
				}
				return
			case "extern":
				c := &Connection{buf: []byte("external")}
				if err := c.WritePrefetchedStream(&dst); err != nil || cap(c.buf) != 8 {
					t.Fatal("unowned")
				}
				return
			}
			cx.freeze()
			if len(cx.FrozenTCPPrefix()) != len(cx.buf) {
				t.Fatal("view")
			}
			cx.unfreeze()
			size := len(cx.buf)
			if err := cx.WritePrefetchedStream(&dst); err != nil {
				t.Fatal(err)
			}
			if dst.Len() != size || !bytes.HasPrefix(dst.Bytes(), []byte("hello")) || len(cx.buf) != 0 {
				t.Fatal("bad prefix")
			}
			shared := name == "shared" || name == "wrapped"
			if (cx.loan != nil) != shared || (cx.buf != nil) != shared {
				t.Fatal("unexpected buffer lifetime")
			}
			if err := cx.WritePrefetchedStream(&dst); err != nil || dst.Len() != size {
				t.Fatal("duplicate prefix")
			}
			cx.returnMatchBuffer()
			if cx.loan != nil {
				t.Fatal("loan leak")
			}
		})
	}
}
