//go:build linux && se_ready

package l4proxy

import (
	"errors"
	"io"
	"syscall"
	"testing"

	"golang.org/x/sys/unix"
)

// Capacity-one sources let us deterministically return an error before
// the second callback, just like a deadline or close between poll calls.
type onceSource struct {
	syscall.RawConn
	fd   int
	read bool
}

func (s *onceSource) Read(f func(uintptr) bool) error {
	if s.read {
		return io.ErrClosedPipe
	}
	s.read = true
	if !f(uintptr(s.fd)) {
		return io.ErrNoProgress
	}
	return nil
}

type failWriter struct{ err error }

func (w failWriter) Write(b []byte) (int, error) { return len(b) - 1, w.err }

func blockPair(t testing.TB) [2]int {
	t.Helper()
	pair, err := unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM|unix.SOCK_CLOEXEC|unix.SOCK_NONBLOCK, 0)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { unix.Close(pair[0]); unix.Close(pair[1]) })
	return pair
}
func TestReadyReleaseOnExit(t *testing.T) {
	fds := blockPair(t)
	for _, tc := range []struct {
		dst       io.Writer
		countRead bool
		want      uint64
		err       error
	}{
		{io.Discard, false, 5, io.ErrClosedPipe},
		{failWriter{nil}, false, 4, io.ErrShortWrite},
		{failWriter{io.ErrUnexpectedEOF}, false, 4, io.ErrUnexpectedEOF},
		{failWriter{io.ErrUnexpectedEOF}, true, 5, io.ErrUnexpectedEOF},
	} {
		for len(freeRelayBlocks) > 0 {
			<-freeRelayBlocks
		}
		expected := new(relayBlock)
		releaseBlock(expected)
		if n, err := unix.Write(fds[0], []byte("hello")); n != 5 || err != nil {
			t.Fatal(n, err)
		}
		var got uint64
		err := readyCopy(tc.dst, &onceSource{fd: fds[1]}, func(n uint64) { got += n }, tc.countRead)
		if !errors.Is(err, tc.err) || got != tc.want {
			t.Fatalf("count=%d error=%v", got, err)
		}
		if len(freeRelayBlocks) != 1 || <-freeRelayBlocks != expected {
			t.Fatal("relay buffer lost or released twice")
		}
	}
}
func BenchmarkReadyReader(b *testing.B) {
	pair := blockPair(b)
	payload := make([]byte, 1536)
	count := func(uint64) {}
	b.SetBytes(int64(len(payload)))
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		if n, err := unix.Write(pair[0], payload); n != len(payload) || err != nil {
			b.Fatal(n, err)
		}
		err := readyCopy(io.Discard, &onceSource{fd: pair[1]}, count, true)
		if err != io.ErrClosedPipe {
			b.Fatal(err)
		}
	}
}
