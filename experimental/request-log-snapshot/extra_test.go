package caddyhttp

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/caddyserver/caddy/v2/modules/caddytls"
	"go.uber.org/zap"
)

func TestRequestLogSnapshotAccessAndErrorPipeline(t *testing.T) {
	for _, fail := range []bool{false, true} {
		for _, credentials := range []bool{false, true} {
			var access, errors bytes.Buffer
			s := &Server{logger: zap.NewNop(), errorLogger: testLogger(errors.Write), accessLogger: testLogger(access.Write), Logs: &ServerLogConfig{ShouldLogCredentials: credentials}, tlsApp: &caddytls.TLS{},
				primaryHandlerChain: HandlerFunc(func(w http.ResponseWriter, r *http.Request) error {
					r.Header["X-Original"][0] = "changed-header"
					r.Header["Cookie"][0] = "changed-secret"
					r.Header.Set("Added", "changed-added")
					r.Host = "changed-host"
					r.RequestURI = "/changed-uri"
					if fail {
						return Error(http.StatusBadGateway, io.ErrUnexpectedEOF)
					}
					w.WriteHeader(http.StatusNoContent)
					return nil
				})}
			r := httptest.NewRequest("GET", "http://example.test/original", nil)
			r.Header.Set("X-Original", "original-header")
			r.Header.Set("Cookie", "original-secret")
			w := httptest.NewRecorder()
			s.ServeHTTP(w, r)
			if !fail && w.Code != http.StatusNoContent || fail && w.Code != http.StatusBadGateway {
				t.Fatalf("unexpected status %d", w.Code)
			}
			logs := [][]byte{access.Bytes()}
			if fail {
				logs = append(logs, errors.Bytes())
			}
			for _, raw := range logs {
				var entry map[string]interface{}
				if err := json.Unmarshal(bytes.TrimSpace(raw), &entry); err != nil {
					t.Fatal(err)
				}
				request := entry["request"].(map[string]interface{})
				headers := request["headers"].(map[string]interface{})
				if request["host"] != "example.test" || request["uri"] != "http://example.test/original" {
					t.Fatalf("original metadata missing: %#v", request)
				}
				if headers["X-Original"].([]interface{})[0] != "original-header" || headers["Added"] != nil {
					t.Fatalf("original headers missing: %#v", headers)
				}
				want := "REDACTED"
				if credentials {
					want = "original-secret"
				}
				if headers["Cookie"].([]interface{})[0] != want {
					t.Fatalf("credential policy changed: %#v", headers)
				}
			}
		}
	}
}

func TestRequestLogSnapshotConcurrentOriginalHeaderMutation(t *testing.T) {
	r := httptest.NewRequest("GET", "http://example.test/", nil)
	r.Header.Set("X-Original", "original")
	s := snapshotRequestLog(r, false)
	done := make(chan struct{})
	go func() {
		defer close(done)
		for i := 0; i < 1000; i++ {
			r.Header["X-Original"][0] = "changed"
			r.Header["Other"] = []string{"added"}
			delete(r.Header, "Other")
		}
	}()
	for i := 0; i < 1000; i++ {
		fields := snapshotFields(t, s)
		h := fields["headers"].(map[string]interface{})
		if h["X-Original"].([]interface{})[0] != "original" {
			t.Fatal("snapshot aliases original")
		}
	}
	<-done
}
