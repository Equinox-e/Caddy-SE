//go:build linux && se_ready

package l4proxy

import (
	"bytes"
	"errors"
	"io"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// Tight Unix stream buffers force a partial write in the first block.
// The receiver deliberately does not read until the first deadline expires.
func TestReadyWriteDeadlineAndResume(t *testing.T) {
	addr := &net.UnixAddr{Name: filepath.Join(t.TempDir(), "write.sock"), Net: "unix"}
	l, err := net.ListenUnix("unix", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	sender, err := net.DialUnix("unix", nil, addr)
	if err != nil {
		t.Fatal(err)
	}
	defer sender.Close()
	receiver, err := l.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	defer receiver.Close()
	if err := sender.SetWriteBuffer(1024); err != nil {
		t.Fatal(err)
	}
	raw, err := sender.SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	out := readyDestination(sender, raw)
	buf := make([]byte, len(relayBlock{}))
	for i := range buf {
		buf[i] = byte(i*19 + i/119)
	}
	if err := sender.SetWriteDeadline(time.Now().Add(150 * time.Millisecond)); err != nil {
		t.Fatal(err)
	}
	n, err := out.Write(buf)
	if n <= 0 || n >= len(buf) || !errors.Is(err, os.ErrDeadlineExceeded) {
		t.Fatalf("first write got %d bytes and %v", n, err)
	}
	end := time.Now().Add(4 * time.Second)
	if err := sender.SetWriteDeadline(end); err != nil {
		t.Fatal(err)
	}
	if err := receiver.SetReadDeadline(end); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() {
		got, err := io.ReadAll(receiver)
		if err == nil && !bytes.Equal(got, buf) {
			err = errors.New("duplicated or missing bytes after write timeout")
		}
		done <- err
	}()
	m, err := out.Write(buf[n:])
	if err != nil || n+m != len(buf) {
		t.Fatalf("resume got %d, %v", m, err)
	}
	if err := sender.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if n, err := out.Write(buf[:1]); n != 0 || err == nil {
		t.Fatalf("write after CloseWrite returned %d, %v", n, err)
	}
}

func TestReadyClosedWrite(t *testing.T) {
	sender, _ := fastPair(t)
	raw, err := sender.SyscallConn()
	if err != nil {
		t.Fatal(err)
	}
	out := readyDestination(sender, raw)
	if n, err := out.Write(nil); n != 0 || err != nil {
		t.Fatal(n, err)
	}
	if err := sender.Close(); err != nil {
		t.Fatal(err)
	}
	if n, err := out.Write([]byte("after close")); n != 0 || !errors.Is(err, net.ErrClosed) {
		t.Fatalf("closed socket returned %d, %v", n, err)
	}
}
