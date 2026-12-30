//go:build linux && amd64 && cgo && se_local_rust

package caddyhttp

/*
#cgo LDFLAGS: -L${SRCDIR}/../../../cmd/bedolaga-caddy/.se-assets-b0112d1f -laolabARCHIVEHASH -ldl -lpthread -lm
#include <stdlib.h>
#include <stdint.h>
typedef struct Config se_cfg;
typedef struct Session se_conn;
typedef struct {
    uint16_t version;
    uint16_t cipher;
    char sni[256];
    char alpn[16];
} se_hello;
extern se_cfg *se_site_new(const char *,const char *);
extern void se_site_drop(se_cfg *);
extern se_conn *se_site_open(const se_cfg *);
extern void se_site_free(se_conn *);
extern int se_site_step(se_conn *,int,int,void *,size_t,size_t *);
extern int se_site_hello(const se_conn *,se_hello *);
extern void se_site_close(se_conn *,int);
*/
import "C"

import (
	"bytes"
	"context"
	"crypto/tls"
	"errors"
	"fmt"
	"io"
	"net"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"unsafe"

	"github.com/caddyserver/caddy/v2"
	"golang.org/x/net/http2"
)

// LocalStaticTLS is an explicit TLS endpoint for an application-owned Unix
// socket. It has a single file-based identity. It never replaces TCP, mTLS,
// ACME, a Caddy TLS policy, or a listener with other wrappers.
type LocalStaticTLS struct {
	Certificate string `json:"certificate"`
	Key         string `json:"key"`
}

func (s *Server) validateSELocal() error {
	c := s.SELocalTLS
	if c == nil {
		return nil
	}
	if len(s.Listen) != 1 || s.AutoHTTPS == nil || !s.AutoHTTPS.Disabled || len(s.TLSConnPolicies) != 0 || len(s.ListenerWrappersRaw) != 0 || len(s.listenerWrappers) != 0 || s.ListenProtocols != nil {
		return errors.New("se_local_tls needs one private Unix listener with automation disabled and no other TLS policy or wrappers")
	}
	a, e := caddy.ParseNetworkAddress(s.Listen[0])
	if e != nil || a.Network != "unix" || !strings.HasPrefix(a.Host, "/") || len(s.Protocols) != 2 || !s.protocol("h1") || !s.protocol("h2") {
		return errors.New("se_local_tls requires an absolute Unix stream path and explicit h1+h2")
	}
	if !filepath.IsAbs(c.Certificate) || !filepath.IsAbs(c.Key) || strings.ContainsRune(c.Key, 0) || strings.ContainsRune(c.Certificate, 0) {
		return errors.New("absolute certificate and key paths required")
	}
	ctx, e := c.makeContext()
	if e != nil {
		return e
	}
	C.se_site_drop(ctx)
	return nil
}
func (c *LocalStaticTLS) makeContext() (*C.se_cfg, error) {
	chain, key := C.CString(c.Certificate), C.CString(c.Key)
	defer C.free(unsafe.Pointer(chain))
	defer C.free(unsafe.Pointer(key))
	ctx := C.se_site_new(chain, key)
	if ctx == nil {
		return nil, errors.New("cannot configure local TLS, check the certificate and key files")
	}
	return ctx, nil
}

type seLocalListener struct {
	net.Listener
	mu  sync.Mutex
	ctx *C.se_cfg
}

func (c *LocalStaticTLS) wrap(ln net.Listener) (net.Listener, error) {
	if ln.Addr().Network() != "unix" {
		return nil, errors.New("only Unix streams are supported")
	}
	ctx, e := c.makeContext()
	if e != nil {
		return nil, e
	}
	return &seLocalListener{Listener: ln, ctx: ctx}, nil
}

func (l *seLocalListener) Accept() (net.Conn, error) {
	conn, e := l.Listener.Accept()
	if e != nil {
		return nil, e
	}
	u, ok := conn.(*net.UnixConn)
	if !ok {
		conn.Close()
		return nil, errors.New("expected Unix stream")
	}
	raw, e := u.SyscallConn()
	if e != nil {
		u.Close()
		return nil, e
	}
	l.mu.Lock()
	var session *C.se_conn
	if l.ctx != nil {
		e = raw.Control(func(fd uintptr) { session = C.se_site_open(l.ctx) })
	} else {
		e = net.ErrClosed
	}
	l.mu.Unlock()
	if e != nil || session == nil {
		if session != nil {
			C.se_site_free(session)
		}
		u.Close()
		if e == nil {
			e = errors.New("could not initialize local TLS")
		}
		return nil, e
	}
	// No handshake in Accept: idle clients cannot block new admissions.
	return &seLocalConn{Conn: u, raw: raw, session: session}, nil
}
func (l *seLocalListener) Close() error {
	err := l.Listener.Close()
	l.mu.Lock()
	if l.ctx != nil {
		C.se_site_drop(l.ctx)
		l.ctx = nil
	}
	l.mu.Unlock()
	return err
}

// One rustls session, guarded during each nonblocking library call. Netpoll
// owns all waits, so a reader can sleep without blocking a writer. Close
// frees the rustls session before releasing its underlying file descriptor.
type seLocalConn struct {
	net.Conn
	raw                syscall.RawConn
	mu, reader, writer sync.Mutex
	session            *C.se_conn
	once               sync.Once
	hsErr              error
	state              tls.ConnectionState
	failed             bool
	pre                int
}

func (c *seLocalConn) ConnectionState() tls.ConnectionState {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.state
}

func (c *seLocalConn) exchange(op int, b []byte) (int, error) {
	var n C.size_t
	var status C.int
	var failure error
	writing := op == 2
	attempt := func(fd uintptr) bool {
		c.mu.Lock()
		defer c.mu.Unlock()
		if c.session == nil {
			failure = net.ErrClosed
			return true
		}
		if c.failed {
			failure = io.ErrUnexpectedEOF
			return true
		}
		// Pass the address of a byte in the original slice directly to cgo.
		// HTTP/2 embeds its frame header in a struct with unrelated Go pointers.
		// The library may access only the supplied byte range during this call.
		if len(b) == 0 {
			status = C.se_site_step(c.session, C.int(fd), C.int(op), nil, 0, &n)
		} else {
			status = C.se_site_step(c.session, C.int(fd), C.int(op), unsafe.Pointer(&b[0]), C.size_t(len(b)), &n)
		}
		switch status {
		case 0:
			return true
		case 1:
			return writing
		case 2:
			return !writing
		case 3:
			failure = io.EOF
		default:
			c.failed = true
			failure = fmt.Errorf("local TLS operation %d failed (%d)", op, status)
		}
		return true
	}
	for {
		var err error
		if writing {
			err = c.raw.Write(attempt)
		} else {
			err = c.raw.Read(attempt)
		}
		if err != nil {
			if op != 1 {
				c.mu.Lock()
				c.failed = true
				c.mu.Unlock()
			}
			return int(n), err
		}
		if failure != nil {
			return int(n), failure
		}
		if status == 0 {
			return int(n), nil
		}
		writing = status == 2
	}
}

// Go 1.27 net/http observes the negotiated ALPN and TLS state before
// selecting HTTP/1.1 or HTTP/2. Shutdown must interrupt a blocked handshake.
func (c *seLocalConn) HandshakeContext(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}
	c.once.Do(func() {
		stop := context.AfterFunc(ctx, func() { _ = c.Close() })
		c.handshake()
		if !stop() {
			c.hsErr = ctx.Err()
		}
	})
	return c.hsErr
}
func (c *seLocalConn) handshake() {
	if _, c.hsErr = c.exchange(0, nil); c.hsErr != nil {
		return
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.session == nil {
		c.hsErr = net.ErrClosed
		return
	}
	var h C.se_hello
	if C.se_site_hello(c.session, &h) != 1 {
		c.hsErr = errors.New("missing TLS parameters")
		c.failed = true
		return
	}
	c.state = tls.ConnectionState{HandshakeComplete: true, Version: uint16(h.version), DidResume: false, CipherSuite: uint16(h.cipher), ServerName: C.GoString(&h.sni[0]), NegotiatedProtocol: C.GoString(&h.alpn[0]), NegotiatedProtocolIsMutual: true}
}
func (c *seLocalConn) Read(b []byte) (int, error) {
	if len(b) == 0 {
		return 0, nil
	}
	c.reader.Lock()
	defer c.reader.Unlock()
	c.once.Do(c.handshake)
	if c.hsErr != nil {
		return 0, c.hsErr
	}
	n, err := c.exchange(1, b)
	// Caddy uses Go's HTTP/2 preface detection for wrapped TLS connections.
	// Only accept the HTTP version selected during ALPN negotiation.
	const pre = http2.ClientPreface
	if n > 0 && c.pre < len(pre) {
		k := min(n, len(pre)-c.pre)
		if !bytes.Equal(b[:k], []byte(pre[c.pre:c.pre+k])) {
			if c.state.NegotiatedProtocol == "h2" {
				return 0, errors.New("missing HTTP/2 preface")
			}
			c.pre = len(pre)
		} else {
			c.pre += k
			if c.pre == len(pre) && c.state.NegotiatedProtocol != "h2" {
				return 0, errors.New("HTTP/2 requires ALPN")
			}
		}
	}
	return n, err
}
func (c *seLocalConn) Write(b []byte) (int, error) {
	if len(b) == 0 {
		return 0, nil
	}
	c.writer.Lock()
	defer c.writer.Unlock()
	c.once.Do(c.handshake)
	if c.hsErr != nil {
		return 0, c.hsErr
	}
	return c.exchange(2, b)
}
func (c *seLocalConn) Close() error {
	c.mu.Lock()
	if c.session == nil {
		c.mu.Unlock()
		return net.ErrClosed
	}
	if c.state.HandshakeComplete && !c.failed {
		_ = c.raw.Control(func(fd uintptr) { C.se_site_close(c.session, C.int(fd)) })
	}
	C.se_site_free(c.session)
	c.session = nil
	c.mu.Unlock()
	return c.Conn.Close()
}
