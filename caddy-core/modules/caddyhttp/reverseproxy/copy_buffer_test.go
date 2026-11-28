package reverseproxy

import (
	"bytes"
	"context"
	"errors"
	"io"
	"strings"
	"testing"

	"go.uber.org/zap"
	"go.uber.org/zap/zaptest/observer"
)

type terminalBodyReader struct {
	err  error
	done bool
}

func (r *terminalBodyReader) Read(p []byte) (int, error) {
	if r.done {
		return 0, io.EOF
	}
	r.done = true
	return copy(p, "body"), r.err
}

type partialBodyWriter struct {
	bytes.Buffer
	limit int
	err   error
}

func (w *partialBodyWriter) Write(p []byte) (int, error) {
	n := len(p)
	if n > w.limit {
		n = w.limit
	}
	w.Buffer.Write(p[:n])
	return n, w.err
}

func TestCopyBufferPreservesFailuresAndLogging(t *testing.T) {
	for _, verbose := range []bool{false, true} {
		for _, tc := range []struct {
			name                       string
			readErr, writeErr, wantErr error
			limit                      int
			prefix                     string
		}{
			{"EOF with data", io.EOF, nil, nil, 4, ""},
			{"truncated body", io.ErrUnexpectedEOF, nil, io.ErrUnexpectedEOF, 4, "reading:"},
			{"cancellation", context.Canceled, nil, context.Canceled, 4, "reading:"},
			{"short write", io.EOF, nil, io.ErrShortWrite, 2, ""},
			{"write takes precedence", io.ErrUnexpectedEOF, io.ErrClosedPipe, io.ErrClosedPipe, 2, "writing:"},
		} {
			t.Run(tc.name+map[bool]string{false: "/quiet", true: "/verbose"}[verbose], func(t *testing.T) {
				core, observed := observer.New(zap.DebugLevel)
				var logger *zap.Logger
				if verbose {
					logger = zap.New(core)
				}
				writer := &partialBodyWriter{limit: tc.limit, err: tc.writeErr}
				n, err := (Handler{}).copyBuffer(writer, &terminalBodyReader{err: tc.readErr}, nil, logger)
				if n != int64(tc.limit) || writer.String() != "body"[:tc.limit] || !errors.Is(err, tc.wantErr) {
					t.Fatalf("n=%d body=%q err=%v", n, writer.String(), err)
				}
				if tc.prefix != "" && !strings.HasPrefix(err.Error(), tc.prefix) {
					t.Fatal(err)
				}
				if verbose {
					writes := observed.FilterMessage("wrote to downstream").All()
					if len(writes) != 1 || writes[0].ContextMap()["read"] != int64(4) || writes[0].ContextMap()["written_total"] != int64(tc.limit) {
						t.Fatalf("missing copy accounting: %+v", writes)
					}
				} else if observed.Len() != 0 {
					t.Fatal("quiet copy logged")
				}
			})
		}
	}
}

func BenchmarkCopyBufferQuiet(b *testing.B) {
	for _, tc := range []struct {
		name   string
		logger *zap.Logger
	}{{"nil", nil}, {"nop", zap.NewNop()}} {
		b.Run(tc.name, func(b *testing.B) {
			body := bytes.Repeat([]byte("b"), 1024)
			buf := make([]byte, defaultBufferSize)
			var reader bytes.Reader
			b.ReportAllocs()
			b.ResetTimer()
			for range b.N {
				reader.Reset(body)
				if _, err := (Handler{}).copyBuffer(io.Discard, &reader, buf, tc.logger); err != nil {
					b.Fatal(err)
				}
			}
		})
	}
}
