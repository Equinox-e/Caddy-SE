//go:build linux && se_ready

package l4proxy

import (
	"bytes"
	"io"
	"net"
	"sync/atomic"
	"testing"
	"time"

	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
)

func TestReadyFullDuplex(t *testing.T) {
	client, down := fastPair(t)
	up, backend := fastPair(t)
	hello := []byte("hello")
	cx := layer4.WrapConnection(down, hello, zap.NewNop())
	done := make(chan bool, 1)
	h := &Handler{logger: zap.NewNop()}
	go func() { done <- h.tryReadyRelay(cx, []net.Conn{up}) }()
	upload := bytes.Repeat([]byte{9, 7, 5}, 1<<19)
	reply := bytes.Repeat([]byte{1, 2, 3}, 1<<19)
	errs := make(chan error, 2)
	for c, p := range map[*net.TCPConn][]byte{client: upload, backend: reply} {
		go func() {
			_, err := c.Write(p)
			if err == nil {
				err = c.CloseWrite()
			}
			errs <- err
		}()
	}
	reads := make(chan bool, 2)
	for c, p := range map[*net.TCPConn][]byte{client: reply, backend: append(hello, upload...)} {
		go func() { b, err := io.ReadAll(c); reads <- err == nil && bytes.Equal(b, p) }()
	}
	for range 2 {
		if err := <-errs; err != nil {
			t.Fatal(err)
		}
		if !<-reads {
			t.Fatal("truncated or unexpected bytes")
		}
	}
	select {
	case ok := <-done:
		if !ok {
			t.Fatal("skipped")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("stuck")
	}
}

func TestReadyIdle(t *testing.T) {
	// Put a single block in the otherwise empty pool. If waiting for data
	// retains the block, the deadline check below will observe an empty pool.
	for len(freeRelayBlocks) > 0 {
		<-freeRelayBlocks
	}
	releaseBlock(new(relayBlock))
	client, down := fastPair(t)
	up, backend := fastPair(t)
	raw, err := down.SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	var count atomic.Uint64
	done := make(chan error, 1)
	go func() { done <- readyCopy(up, raw, func(n uint64) { count.Add(n) }, true) }()
	if _, err = client.Write([]byte("ready")); err != nil {
		t.Fatal(err)
	}
	if _, err = io.ReadFull(backend, make([]byte, 5)); err != nil {
		t.Fatal(err)
	}
	time.Sleep(10 * time.Millisecond)
	if count.Load() != 5 || len(freeRelayBlocks) != 1 {
		t.Error("idle relay retained buffer")
	}
	if err = down.SetReadDeadline(time.Now()); err != nil {
		t.Fatal(err)
	}
	select {
	case err = <-done:
		if e, ok := err.(net.Error); !ok || !e.Timeout() {
			t.Fatalf("deadline: %v", err)
		}
	case <-time.After(time.Second):
		t.Fatal("missed deadline")
	}
}
