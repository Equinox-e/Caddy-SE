//go:build linux && amd64 && cgo && se_local_rust

package caddyhttp

import (
	"bytes"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/pem"
	"errors"
	"io"
	"math/big"
	"net"
	"os"
	"path/filepath"
	"testing"
	"time"

	"github.com/caddyserver/caddy/v2/modules/caddytls"
)

func portPair(t *testing.T, serial int64) (*LocalStaticTLS, *x509.CertPool) {
	t.Helper()
	dir := t.TempDir()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	template := x509.Certificate{SerialNumber: big.NewInt(serial), DNSNames: []string{"test.local"}, NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour), KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	cert, err := x509.CreateCertificate(rand.Reader, &template, &template, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	pk, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		t.Fatal(err)
	}
	cfg := &LocalStaticTLS{Certificate: filepath.Join(dir, "leaf.pem"), Key: filepath.Join(dir, "key.pem")}
	put := func(path, tag string, der []byte) {
		if err := os.WriteFile(path, pem.EncodeToMemory(&pem.Block{Type: tag, Bytes: der}), 0600); err != nil {
			t.Fatal(err)
		}
	}
	put(cfg.Certificate, "CERTIFICATE", cert)
	put(cfg.Key, "PRIVATE KEY", pk)
	roots := x509.NewCertPool()
	leaf, err := x509.ParseCertificate(cert)
	if err != nil {
		t.Fatal(err)
	}
	roots.AddCert(leaf)
	return cfg, roots
}
func TestSESiteConfig(t *testing.T) {
	c1, _ := portPair(t, 1)
	c2, _ := portPair(t, 2)
	srv := func() *Server {
		return &Server{SELocalTLS: c1, AutoHTTPS: &AutoHTTPSConfig{Disabled: true}, Listen: []string{"unix//tmp/only.sock|0600"}, Protocols: []string{"h1", "h2"}}
	}
	if e := srv().validateSELocal(); e != nil {
		t.Fatal(e)
	}
	for _, f := range []func(*Server){
		func(s *Server) { s.Listen = []string{"127.0.0.1:7777"} },
		func(s *Server) { s.Listen = []string{"unixgram//tmp/x.sock"} },
		func(s *Server) { s.Listen = append(s.Listen, "unix//tmp/2.sock") },
		func(s *Server) { s.AutoHTTPS.Disabled = false },
		func(s *Server) { s.TLSConnPolicies = caddytls.ConnectionPolicies{new(caddytls.ConnectionPolicy)} },
		func(s *Server) { s.Protocols = append(s.Protocols, "h2c") },
		func(s *Server) { s.SELocalTLS = &LocalStaticTLS{Certificate: c1.Certificate, Key: c2.Key} },
	} {
		s := srv()
		f(s)
		if e := s.validateSELocal(); e == nil {
			t.Fatal("accepted invalid endpoint")
		}
	}
}
func portListener(t *testing.T, c *LocalStaticTLS) net.Listener {
	t.Helper()
	base, e := net.Listen("unix", filepath.Join(t.TempDir(), "x"))
	if e != nil {
		t.Fatal(e)
	}
	l, e := c.wrap(base)
	if e != nil {
		base.Close()
		t.Fatal(e)
	}
	t.Cleanup(func() { l.Close() })
	return l
}
func portConnect(t *testing.T, l net.Listener) (net.Conn, *seLocalConn) {
	t.Helper()
	c, e := net.DialTimeout("unix", l.Addr().String(), time.Second)
	if e != nil {
		t.Fatal(e)
	}
	d, e := l.Accept()
	if e != nil {
		c.Close()
		t.Fatal(e)
	}
	t.Cleanup(func() { c.Close(); d.Close() })
	c.SetDeadline(time.Now().Add(time.Second * 5))
	d.SetDeadline(time.Now().Add(time.Second * 5))
	return c, d.(*seLocalConn)
}
func TestSESiteTLS(t *testing.T) {
	cfg, roots := portPair(t, 17)
	l := portListener(t, cfg)
	for _, proto := range []string{"http/1.1", "h2"} {
		for _, v := range []uint16{tls.VersionTLS13, tls.VersionTLS12} {
			raw, d := portConnect(t, l)
			c := tls.Client(raw, &tls.Config{ServerName: "test.local", RootCAs: roots, NextProtos: []string{proto}, MinVersion: v, MaxVersion: v})
			tx := []byte("GET / HTTP/1.1\r\n\r\n")
			if proto == "h2" {
				tx = []byte("PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n")
			}
			ch := make(chan error, 1)
			go func() {
				// Like a Go HTTP/2 framer, keep the IO slice inside a pointer-bearing
				// object. Passing an opaque unsafe.Pointer loses its slice boundaries.
				frame := &struct {
					prev   *seLocalConn
					header [32]byte
					after  *seLocalConn
				}{prev: d, after: d}
				buf := frame.header[:len(tx)]
				_, e := io.ReadFull(d, buf)
				if e == nil && !bytes.Equal(buf, tx) {
					e = io.ErrUnexpectedEOF
				}
				if e == nil {
					_, e = d.Write(buf)
				}
				ch <- e
			}()
			if _, e := c.Write(tx); e != nil {
				t.Fatal(e)
			}
			buf := make([]byte, len(tx))
			if _, e := io.ReadFull(c, buf); e != nil || !bytes.Equal(buf, tx) {
				t.Fatal(e)
			}
			if e := <-ch; e != nil {
				t.Fatal(e)
			}
			a, b := c.ConnectionState(), d.ConnectionState()
			if !b.HandshakeComplete || b.ServerName != "test.local" || b.NegotiatedProtocol != proto || a.CipherSuite != b.CipherSuite || b.Version != v {
				t.Fatal("session state mismatch")
			}
			c.Close()
			d.Close()
		}
	}
}
func TestSESiteAbort(t *testing.T) {
	cfg, roots := portPair(t, 1)
	l := portListener(t, cfg)
	for _, name := range []string{"wrong", "bad-alpn", "plain", "timeout"} {
		t.Run(name, func(t *testing.T) {
			raw, d := portConnect(t, l)
			defer raw.Close()
			ch := make(chan error, 1)
			go func() { _, e := d.Read(make([]byte, 80)); d.Close(); ch <- e }()
			switch name {
			case "plain":
				raw.Write([]byte("GET / HTTP/1.1\r\n\r\n"))
				raw.Close()
			case "timeout":
				d.SetReadDeadline(time.Now().Add(time.Millisecond * 25))
			default:
				cc := &tls.Config{ServerName: "test.local", RootCAs: roots, NextProtos: []string{"h2"}}
				if name == "wrong" {
					cc.ServerName = "other.local"
				} else {
					cc.NextProtos = []string{"h3"}
				}
				if e := tls.Client(raw, cc).Handshake(); e == nil {
					t.Fatal("unexpected success")
				}
				raw.Close()
			}
			if e := <-ch; e == nil {
				t.Fatal("unexpected request")
			}
		})
	}
}
func TestSESiteDuplexAndDrain(t *testing.T) {
	c, roots := portPair(t, 11)
	l := portListener(t, c)
	raw, d := portConnect(t, l)
	if e := l.Close(); e != nil {
		t.Fatal(e)
	}
	client := tls.Client(raw, &tls.Config{ServerName: "test.local", RootCAs: roots, NextProtos: []string{"http/1.1"}})
	d.Conn.(*net.UnixConn).SetWriteBuffer(4096)
	a, b := bytes.Repeat([]byte("input-direction-"), 80000), bytes.Repeat([]byte("output-direction-"), 81000)
	errors := make(chan error, 4)
	send := func(c net.Conn, b []byte) { _, e := c.Write(b); errors <- e }
	recv := func(c net.Conn, b []byte) {
		buf := make([]byte, len(b))
		_, e := io.ReadFull(c, buf)
		if e == nil && !bytes.Equal(buf, b) {
			e = io.ErrUnexpectedEOF
		}
		errors <- e
	}
	go send(client, a)
	go recv(d, a)
	go send(d, b)
	time.Sleep(time.Millisecond * 15)
	go recv(client, b)
	for range 4 {
		if e := <-errors; e != nil {
			t.Fatal(e)
		}
	}
	go func() { _, e := d.Read(make([]byte, 1)); errors <- e }()
	time.Sleep(time.Millisecond)
	d.Close()
	if e := <-errors; e == nil {
		t.Fatal("read after close")
	}
}
func TestSESiteCancelHandshake(t *testing.T) {
	c, _ := portPair(t, 91)
	l := portListener(t, c)
	raw, d := portConnect(t, l)
	defer raw.Close()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	r := make(chan error, 1)
	go func() { r <- d.HandshakeContext(ctx) }()
	if _, err := raw.Write([]byte{22, 3}); err != nil {
		t.Fatal(err)
	}
	cancel()
	select {
	case e := <-r:
		if !errors.Is(e, context.Canceled) {
			t.Fatalf("expected cancellation, got %v", e)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("cancellation did not interrupt a read")
	}
}

func TestSESiteALPNMismatch(t *testing.T) {
	cfg, roots := portPair(t, 92)
	l := portListener(t, cfg)
	for _, v := range []string{"h2", "http/1.1"} {
		raw, d := portConnect(t, l)
		c := tls.Client(raw, &tls.Config{ServerName: "test.local", RootCAs: roots, NextProtos: []string{v}})
		done := make(chan error, 1)
		go func() {
			if e := d.HandshakeContext(context.Background()); e != nil {
				done <- e
				return
			}
			_, e := io.ReadFull(d, make([]byte, 24))
			done <- e
		}()
		tx := []byte("PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n")
		if v == "h2" {
			tx = []byte("GET / HTTP/1.1\r\nHost: local\r\n\r\n")
		}
		if _, e := c.Write(tx); e != nil {
			t.Fatal(e)
		}
		if e := <-done; e == nil || !d.ConnectionState().HandshakeComplete {
			t.Fatalf("expected rejection after valid TLS for %s", v)
		}
		_ = c.Close()
		_ = d.Close()
	}
}
func TestSESiteWriteProgress(t *testing.T) {
	cfg, roots := portPair(t, 93)
	l := portListener(t, cfg)
	raw, d := portConnect(t, l)
	c := tls.Client(raw, &tls.Config{ServerName: "test.local", RootCAs: roots, NextProtos: []string{"http/1.1"}})
	defer c.Close()
	d.Conn.(*net.UnixConn).SetWriteBuffer(2048)
	data := bytes.Repeat([]byte("differentiated payload"), 65000)
	out := make(chan error, 1)
	go func() {
		if err := d.HandshakeContext(context.Background()); err != nil {
			out <- err
			return
		}
		n, e := d.Write(data)
		if e == nil && n != len(data) {
			e = io.ErrShortWrite
		}
		out <- e
	}()
	if e := c.Handshake(); e != nil {
		t.Fatal(e)
	}
	time.Sleep(time.Millisecond * 10)
	got := make([]byte, len(data))
	if _, e := io.ReadFull(c, got); e != nil {
		t.Fatal(e)
	}
	if e := <-out; e != nil {
		t.Fatal(e)
	}
	if !bytes.Equal(data, got) {
		t.Fatal("partial send replayed or skipped data")
	}
	if e := d.Close(); e != nil {
		t.Fatal(e)
	}
	if n, e := c.Read(make([]byte, 1)); n != 0 || e != io.EOF {
		t.Fatalf("expected clean TLS close, got %d,%v", n, e)
	}
}

func TestSESitePeerEOF(t *testing.T) {
	cfg, roots := portPair(t, 41)
	l := portListener(t, cfg)
	for _, data := range [][]byte{nil, {22, 3, 3, 0, 20, 1}} {
		raw, s := portConnect(t, l)
		if len(data) > 0 {
			if _, err := raw.Write(data); err != nil {
				t.Fatal(err)
			}
		}
		if err := raw.(*net.UnixConn).CloseWrite(); err != nil {
			t.Fatal(err)
		}
		if err := s.HandshakeContext(context.Background()); err != io.EOF || s.ConnectionState().HandshakeComplete {
			t.Fatalf("early close accepted or not identified as EOF: %v", err)
		}
		if n, err := s.Read(make([]byte, 16)); err == nil || n != 0 {
			t.Fatal("data after failed handshake")
		}
		s.Close()
		raw.Close()
	}
	raw, s := portConnect(t, l)
	done := make(chan error, 1)
	go func() { done <- s.HandshakeContext(context.Background()) }()
	cl := tls.Client(raw, &tls.Config{RootCAs: roots, ServerName: "test.local", NextProtos: []string{"http/1.1"}})
	if err := cl.Handshake(); err != nil {
		t.Fatal(err)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
	if err := raw.(*net.UnixConn).CloseWrite(); err != nil {
		t.Fatal(err)
	}
	if n, err := s.Read(make([]byte, 16)); n != 0 || err == nil || errors.Is(err, io.EOF) {
		t.Fatalf("truncation after handshake: n=%d err=%v", n, err)
	}
}
