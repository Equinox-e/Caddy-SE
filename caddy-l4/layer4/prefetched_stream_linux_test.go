//go:build linux && se_ready

package layer4

import (
	"bytes"
	"testing"
)

func TestPrefetchedStreamState(t *testing.T) {
	var out bytes.Buffer
	cx := &Connection{buf: []byte("hello"), bytesRead: 5}
	cx.freeze()
	if err := cx.WritePrefetchedStream(&out); err == nil {
		t.Fatal("matching must not consume input")
	}
	cx.unfreeze()
	cx.isPacketConn = true
	if err := cx.WritePrefetchedStream(&out); err == nil {
		t.Fatal("cannot drop packet boundaries")
	}
	cx.isPacketConn = false
	if err := cx.WritePrefetchedStream(&out); err != nil {
		t.Fatal(err)
	}
	if out.String() != "hello" || cx.offset != 0 || len(cx.buf) != 0 || cx.bytesRead != 5 {
		t.Fatal("unexpected data or accounting")
	}
}
