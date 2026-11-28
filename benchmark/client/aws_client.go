//go:build linux && amd64 && cgo

package main

/*
#include <openssl/ssl.h>
#include <openssl/err.h>
#include <stdlib.h>
#include <string.h>

static SSL_CTX *bench_context(const char *roots) {
    SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx) return NULL;
    if (!SSL_CTX_set_min_proto_version(ctx, TLS1_3_VERSION) ||
        !SSL_CTX_set_max_proto_version(ctx, TLS1_3_VERSION) ||
        !SSL_CTX_set_ciphersuites(ctx, "TLS_CHACHA20_POLY1305_SHA256") ||
        !SSL_CTX_load_verify_locations(ctx, roots, NULL)) {
        SSL_CTX_free(ctx);
        return NULL;
    }
    SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, NULL);
    return ctx;
}

static SSL *bench_client(SSL_CTX *ctx, int fd, const char *host, int ip) {
    const unsigned char alpn[] = {8,'h','t','t','p','/','1','.','1'};
    SSL *ssl = SSL_new(ctx);
    if (!ssl) return NULL;
    if (!SSL_set_fd(ssl, fd) || SSL_set_alpn_protos(ssl, alpn, sizeof(alpn)) ||
        !(ip ? X509_VERIFY_PARAM_set1_ip_asc(SSL_get0_param(ssl), host) :
          (SSL_set1_host(ssl, host) && SSL_set_tlsext_host_name(ssl, host)))) {
        SSL_free(ssl);
        return NULL;
    }
    return ssl;
}

static int bench_op(SSL *ssl, int op, void *data, int size, int *reason) {
    ERR_clear_error();
    int ret = op == 0 ? SSL_connect(ssl) : op == 1 ? SSL_read(ssl, data, size) : SSL_write(ssl, data, size);
    *reason = ret > 0 ? 0 : SSL_get_error(ssl, ret);
    return ret;
}

static int bench_protocol_ok(SSL *ssl) {
    const unsigned char *alpn = NULL;
    unsigned int len = 0;
    SSL_get0_alpn_selected(ssl, &alpn, &len);
    return SSL_version(ssl) == TLS1_3_VERSION &&
           SSL_get_verify_result(ssl) == X509_V_OK &&
           !strcmp(SSL_get_cipher_name(ssl), "TLS_CHACHA20_POLY1305_SHA256") &&
           (len == 0 || (len == 8 && !memcmp(alpn, "http/1.1", 8)));
}
*/
import "C"

import (
	"fmt"
	"io"
	"net"
	"syscall"
	"unsafe"
)

type benchTLS struct {
	net.Conn
	ssl *C.SSL
	raw syscall.RawConn
}

func newBenchTLSContext(roots string) *C.SSL_CTX {
	path := C.CString(roots)
	defer C.free(unsafe.Pointer(path))
	return C.bench_context(path)
}

func freeBenchTLSContext(ctx *C.SSL_CTX) { C.SSL_CTX_free(ctx) }

func wrapBenchTLS(ctx *C.SSL_CTX, socket net.Conn, hostname string) (*benchTLS, error) {
	raw, err := socket.(*net.TCPConn).SyscallConn()
	if err != nil { return nil, err }
	host := C.CString(hostname)
	defer C.free(unsafe.Pointer(host))
	var ip C.int
	if net.ParseIP(hostname) != nil { ip = 1 }
	conn := &benchTLS{Conn:socket, raw:raw}
	err = raw.Control(func(fd uintptr) { conn.ssl = C.bench_client(ctx, C.int(fd), host, ip) })
	if err != nil { return nil, err }
	if conn.ssl == nil { return nil, fmt.Errorf("initializing AWS-LC TLS client") }
	if _, err := conn.run(0, nil, 0, C.SSL_ERROR_WANT_WRITE); err != nil {
		C.SSL_free(conn.ssl)
		return nil, err
	}
	if C.bench_protocol_ok(conn.ssl) != 1 {
		C.SSL_free(conn.ssl)
		return nil, fmt.Errorf("unexpected TLS protocol, peer verification, cipher or ALPN")
	}
	return conn, nil
}

func (c *benchTLS) run(op C.int, buf unsafe.Pointer, size int, want C.int) (int,error) {
	for {
		var ret, reason C.int
		step := func(_ uintptr) bool {
			ret = C.bench_op(c.ssl, op, buf, C.int(size), &reason)
			return reason != want
		}
		wait := c.raw.Read
		if want == C.SSL_ERROR_WANT_WRITE { wait = c.raw.Write }
		if err := wait(step); err != nil { return 0,err }
		if ret > 0 { return int(ret),nil }
		switch reason {
		case C.SSL_ERROR_WANT_READ, C.SSL_ERROR_WANT_WRITE:
			want = reason
		case C.SSL_ERROR_ZERO_RETURN:
			return 0,io.EOF
		default:
			return 0,fmt.Errorf("AWS-LC TLS operation %d failed with SSL error %d",op,reason)
		}
	}
}

func (c *benchTLS) Read(p []byte) (int,error) {
	if len(p) == 0 { return 0,nil }
	return c.run(1, unsafe.Pointer(&p[0]), len(p), C.SSL_ERROR_WANT_READ)
}

func (c *benchTLS) Write(p []byte) (int,error) {
	if len(p) == 0 { return 0,nil }
	data := C.CBytes(p)
	defer C.free(data)
	return c.run(2, data, len(p), C.SSL_ERROR_WANT_WRITE)
}

func (c *benchTLS) Close() error {
	C.SSL_free(c.ssl)
	return c.Conn.Close()
}
