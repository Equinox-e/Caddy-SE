//go:build linux

package layer4

import (
	"bytes"
	"go.uber.org/zap"
	"io"
	"net"
	"sync/atomic"
	"testing"
	"time"
)

func peekTestPair(t *testing.T) (*net.TCPConn, *Connection) {
	t.Helper()
	t.Setenv("CADDY_KERNEL_PEEK", "1")
	listener, err := net.ListenTCP("tcp", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	client, err := net.DialTCP("tcp", nil, listener.Addr().(*net.TCPAddr))
	if err != nil {
		t.Fatal(err)
	}
	server, err := listener.AcceptTCP()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { client.Close(); server.Close() })
	server.SetDeadline(time.Now().Add(3 * time.Second))
	client.SetDeadline(time.Now().Add(3 * time.Second))
	return client, WrapConnection(server, nil, zap.NewNop())
}
func TestKernelPeekFragmentedFallback(t *testing.T) {
	client, cx := peekTestPair(t)
	client.Write([]byte("abc"))
	if err := cx.prefetch(); err != nil {
		t.Fatal(err)
	}
	if string(cx.buf) != "abc" {
		t.Fatalf("first prefix %q", cx.buf)
	}
	done := make(chan error, 1)
	go func() { done <- cx.prefetch() }()
	select {
	case err := <-done:
		t.Fatalf("prefetch returned without new data: %v", err)
	case <-time.After(20 * time.Millisecond):
	}
	client.Write([]byte("defg"))
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if string(cx.buf) != "abcdefg" {
		t.Fatalf("cumulative prefix %q", cx.buf)
	}
	cx.freeze()
	piece := make([]byte, 2)
	cx.Read(piece)
	cx.unfreeze()
	client.Write([]byte("tail"))
	client.CloseWrite()
	got, err := io.ReadAll(cx)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got, []byte("abcdefgtail")) {
		t.Fatalf("fallback duplicated/lost data: %q", got)
	}
	if atomic.LoadUint64(&cx.bytesRead) != 11 {
		t.Fatalf("double-counted prefix %d", cx.bytesRead)
	}
}
func TestKernelPeekTakeLeavesQueue(t *testing.T) {
	client, cx := peekTestPair(t)
	client.Write([]byte("queued"))
	if err := cx.prefetch(); err != nil {
		t.Fatal(err)
	}
	if !cx.KernelPeekReady() {
		t.Fatal("not ready")
	}
	n, err := cx.TakeKernelPeek()
	if err != nil || n != 6 {
		t.Fatalf("take %d %v", n, err)
	}
	client.CloseWrite()
	got, err := io.ReadAll(cx.Conn)
	if err != nil {
		t.Fatal(err)
	}
	if string(got) != "queued" || len(cx.buf) != 0 {
		t.Fatalf("queue changed %q", got)
	}
}
func TestKernelPeekTimeoutAndFIN(t *testing.T) {
	client, cx := peekTestPair(t)
	client.Write([]byte("short"))
	if err := cx.prefetch(); err != nil {
		t.Fatal(err)
	}
	cx.SetReadDeadline(time.Now().Add(30 * time.Millisecond))
	err := cx.prefetch()
	if e, ok := err.(net.Error); !ok || !e.Timeout() {
		t.Fatalf("expected timeout, got %v", err)
	}
	cx.SetReadDeadline(time.Now().Add(time.Second))
	client.CloseWrite()
	if err = cx.prefetch(); err != io.EOF {
		t.Fatalf("expected FIN/EOF, got %v", err)
	}
	got, err := io.ReadAll(cx)
	if err != nil || string(got) != "short" {
		t.Fatalf("early-FIN fallback: %q %v", got, err)
	}
}
