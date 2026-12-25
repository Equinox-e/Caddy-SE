//go:build linux && se_ready

package l4proxy

import (
	"bytes"
	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
	"io"
	"testing"
)

type introShort struct{ err error }

func (s introShort) Write([]byte) (int, error) { return 1, s.err }
func TestReadyConsumePrefixOnce(t *testing.T) {
	_, down := fastPair(t)
	for _, cause := range []error{nil, io.ErrClosedPipe} {
		cx := layer4.WrapConnection(down, []byte("abcdef"), zap.NewNop())
		var skipped [2]byte
		if n, err := cx.Read(skipped[:]); err != nil || n != 2 {
			t.Fatal(n, err)
		}
		want := cause
		if want == nil {
			want = io.ErrShortWrite
		}
		if err := cx.WritePrefetchedStream(introShort{cause}); err != want {
			t.Fatal(err)
		}
		var got bytes.Buffer
		for i := 0; i < 2; i++ {
			if err := cx.WritePrefetchedStream(&got); err != nil {
				t.Fatal(err)
			}
		}
		if got.String() != "def" || len(cx.MatchingBytes()) != 0 {
			t.Fatal(got.String())
		}
	}
}
