package caddyhttp

import (
	"context"
	"crypto/tls"
	"net/http"
	"reflect"
	"testing"

	"go.uber.org/zap/zapcore"
)

func snapshotFields(t *testing.T, value zapcore.ObjectMarshaler) map[string]interface{} {
	t.Helper()
	enc := zapcore.NewMapObjectEncoder()
	if err := value.MarshalLogObject(enc); err != nil {
		t.Fatal(err)
	}
	return enc.Fields
}

func TestRequestLogSnapshotOriginalAndDeferredFields(t *testing.T) {
	for _, credentials := range []bool{false, true} {
		for _, remote := range []string{"192.0.2.7:1234", "[2001:db8::7]:1234", "@", "invalid"} {
			for _, transfer := range [][]string{nil, {}, {"chunked"}} {
				r, err := http.NewRequest("GET", "https://example.test/original", nil)
				if err != nil {
					t.Fatal(err)
				}
				vars := map[string]interface{}{ClientIPVarKey: "192.0.2.10"}
				r = r.WithContext(context.WithValue(r.Context(), VarsCtxKey, vars))
				r.RemoteAddr, r.RequestURI, r.TransferEncoding = remote, "/original", transfer
				r.Header = http.Header{"Cookie": {"a=b"}, "aUtHoRiZaTiOn": {"secret"}, "Set-Cookie": {}, "Proxy-Authorization": nil, "X-Values": {"first", "second"}, "X-Empty": {}, "X-Nil": nil}
				r.TLS = &tls.ConnectionState{Version: tls.VersionTLS13, ServerName: "example.test"}
				baseline := LoggableHTTPRequest{Request: r.Clone(r.Context()), ShouldLogCredentials: credentials}
				candidate := snapshotRequestLog(r, credentials)
				if !reflect.DeepEqual(snapshotFields(t, baseline), snapshotFields(t, candidate)) {
					t.Fatal("initial snapshot differs")
				}
				r.Header["X-Values"][0] = "changed"
				r.Header["Cookie"][0] = "changed-secret"
				delete(r.Header, "X-Nil")
				r.Header["X-New"] = []string{"new"}
				r.Header["X-Values"] = append(r.Header["X-Values"], "third")
				if len(r.TransferEncoding) > 0 {
					r.TransferEncoding[0] = "changed"
				}
				r.Host, r.Method, r.RequestURI, r.Proto, r.RemoteAddr = "changed", "POST", "/changed", "changed", "changed"
				r.URL.Path = "/changed"
				vars[ClientIPVarKey] = "192.0.2.11"
				r.TLS.ServerName = "deferred-shared-tls.test"
				r.TLS = &tls.ConnectionState{ServerName: "replacement.test"}
				r = r.WithContext(context.Background())
				want, got := snapshotFields(t, baseline), snapshotFields(t, candidate)
				if !reflect.DeepEqual(want, got) {
					t.Fatalf("mutated snapshot differs: want %#v got %#v", want, got)
				}
			}
		}
	}
}

func TestRequestLogSnapshotNilHeaders(t *testing.T) {
	r, _ := http.NewRequest("GET", "http://example.test/", nil)
	r.Header = nil
	if !reflect.DeepEqual(snapshotFields(t, LoggableHTTPRequest{Request: r.Clone(r.Context())}), snapshotFields(t, snapshotRequestLog(r, false))) {
		t.Fatal("nil header representation differs")
	}
}

var requestLogBenchmarkSink zapcore.ObjectMarshaler

func BenchmarkRequestLogSnapshot(b *testing.B) {
	r, _ := http.NewRequest("GET", "http://example.test/", nil)
	r.RemoteAddr = "192.0.2.7:1234"
	r.RequestURI = "/"
	r.Header = http.Header{"Host": {"example.test"}, "User-Agent": {"test-client"}, "Accept": {"*/*"}}
	for _, name := range []string{"clone", "compact"} {
		b.Run(name, func(b *testing.B) {
			b.ReportAllocs()
			for i := 0; i < b.N; i++ {
				if name == "clone" {
					requestLogBenchmarkSink = LoggableHTTPRequest{Request: r.Clone(r.Context())}
				} else {
					requestLogBenchmarkSink = snapshotRequestLog(r, false)
				}
			}
		})
	}
}
