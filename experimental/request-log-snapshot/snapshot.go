package caddyhttp

import (
	"context"
	"crypto/tls"
	"net"
	"net/http"
	"strings"

	"github.com/caddyserver/caddy/v2/internal"
	"go.uber.org/zap/zapcore"
)

// requestLogSnapshot owns the pre-handler fields consumed by request logging.
// Context values and the original TLS state retain the same sharing as Clone.
type requestLogSnapshot struct {
	ctx                                  context.Context
	tls                                  *tls.ConnectionState
	remoteAddr, proto, method, host, uri string
	headers                              []requestLogHeader
	transferEncoding                     []string
	credentials                          bool
}

type requestLogHeader struct {
	name   string
	values []string
}

func snapshotRequestLog(r *http.Request, credentials bool) *requestLogSnapshot {
	s := &requestLogSnapshot{ctx: r.Context(), tls: r.TLS, remoteAddr: r.RemoteAddr,
		proto: r.Proto, method: r.Method, host: r.Host, uri: r.RequestURI,
		credentials: credentials}
	n := len(r.TransferEncoding)
	for _, values := range r.Header {
		n += len(values)
	}
	values := make([]string, n)
	s.headers = make([]requestLogHeader, 0, len(r.Header))
	for name, original := range r.Header {
		var copied []string
		if original != nil {
			copied = values[:len(original):len(original)]
			copy(copied, original)
			values = values[len(original):]
		}
		s.headers = append(s.headers, requestLogHeader{name, copied})
	}
	if r.TransferEncoding != nil {
		s.transferEncoding = values[:len(r.TransferEncoding):len(r.TransferEncoding)]
		copy(s.transferEncoding, r.TransferEncoding)
	}
	return s
}

func (s *requestLogSnapshot) MarshalLogObject(enc zapcore.ObjectEncoder) error {
	ip, port, err := net.SplitHostPort(s.remoteAddr)
	if err != nil {
		ip, port = s.remoteAddr, ""
	}
	enc.AddString("remote_ip", ip)
	enc.AddString("remote_port", port)
	if ip, ok := GetVar(s.ctx, ClientIPVarKey).(string); ok {
		enc.AddString("client_ip", ip)
	}
	enc.AddString("proto", s.proto)
	enc.AddString("method", s.method)
	enc.AddString("host", s.host)
	enc.AddString("uri", s.uri)
	enc.AddObject("headers", requestLogHeaders{s.headers, s.credentials})
	if s.transferEncoding != nil {
		enc.AddArray("transfer_encoding", internal.LoggableStringArray(s.transferEncoding))
	}
	if s.tls != nil {
		enc.AddObject("tls", LoggableTLSConnState(*s.tls))
	}
	return nil
}

type requestLogHeaders struct {
	headers     []requestLogHeader
	credentials bool
}

func (h requestLogHeaders) MarshalLogObject(enc zapcore.ObjectEncoder) error {
	for _, header := range h.headers {
		values := header.values
		if !h.credentials {
			switch strings.ToLower(header.name) {
			case "cookie", "set-cookie", "authorization", "proxy-authorization":
				values = []string{"REDACTED"}
			}
		}
		enc.AddArray(header.name, internal.LoggableStringArray(values))
	}
	return nil
}
