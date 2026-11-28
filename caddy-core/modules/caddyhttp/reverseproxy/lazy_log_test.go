package reverseproxy

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/caddyserver/caddy/v2/modules/caddyhttp"
	"go.uber.org/zap"
	"go.uber.org/zap/zapcore"
)

type logTestTransport func(*http.Request) (*http.Response, error)

func (f logTestTransport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

type truncatedLogBody struct{}

func (truncatedLogBody) Read(p []byte) (int, error) { return copy(p, "partial"), io.ErrUnexpectedEOF }

func TestProxyLazyLogKeepsRequestFieldsAndRedaction(t *testing.T) {
	for _, warning := range []bool{false, true} {
		t.Run(map[bool]string{false: "debug-success", true: "warn-truncated-body"}[warning], func(t *testing.T) {
			var output bytes.Buffer
			level := zapcore.DebugLevel
			if warning {
				level = zapcore.WarnLevel
			}
			logger := zap.New(zapcore.NewCore(zapcore.NewJSONEncoder(zap.NewProductionEncoderConfig()), zapcore.AddSync(&output), level))
			h := minimalHandler(0, &Upstream{Host: new(Host), Dial: "127.0.0.1:18081"})
			h.logger = logger
			h.Transport = logTestTransport(func(r *http.Request) (*http.Response, error) {
				var body io.ReadCloser = io.NopCloser(strings.NewReader("ok"))
				if warning {
					body = io.NopCloser(truncatedLogBody{})
				}
				return &http.Response{StatusCode: 200, Status: "200 OK", Proto: "HTTP/1.1", ProtoMajor: 1, ProtoMinor: 1, Header: make(http.Header), Body: body, ContentLength: 2, Request: r}, nil
			})
			req := httptest.NewRequest(http.MethodGet, "http://example.test/original", nil)
			originalURI := req.RequestURI
			req.Header.Set("Authorization", "Bearer isolated-log-test-secret")
			req = prepareTestRequest(req)
			aborted := false
			func() {
				defer func() {
					if p := recover(); p != nil {
						if p != http.ErrAbortHandler {
							panic(p)
						}
						aborted = true
					}
				}()
				if err := h.ServeHTTP(httptest.NewRecorder(), req, caddyhttp.HandlerFunc(func(http.ResponseWriter, *http.Request) error { return nil })); err != nil {
					t.Fatal(err)
				}
			}()
			if aborted != warning {
				t.Fatalf("abort=%v, warning=%v", aborted, warning)
			}
			if bytes.Contains(output.Bytes(), []byte("isolated-log-test-secret")) {
				t.Fatal("request credential leaked into log")
			}
			found := false
			for _, line := range bytes.Split(bytes.TrimSpace(output.Bytes()), []byte("\n")) {
				var event map[string]any
				if err := json.Unmarshal(line, &event); err != nil {
					t.Fatal(err)
				}
				if event["msg"] != "upstream roundtrip" && event["msg"] != "aborting with incomplete response" {
					continue
				}
				request, ok := event["request"].(map[string]any)
				if !ok || request["method"] != "GET" || request["uri"] != originalURI || event["upstream"] != "127.0.0.1:18081" {
					t.Fatalf("request/upstream log fields lost: %v", event)
				}
				found = true
			}
			if !found {
				t.Fatalf("expected proxy log entry missing: %s", output.String())
			}
		})
	}
}
