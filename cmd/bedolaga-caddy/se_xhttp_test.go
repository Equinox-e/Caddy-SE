//go:build linux && cgo && se_xhttp

package main

import (
	"bufio"
	"bytes"
	"crypto/tls"
	"crypto/x509"
	"encoding/pem"
	"fmt"
	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"testing"
	"time"

	"github.com/caddyserver/caddy/v2"
	"github.com/caddyserver/caddy/v2/caddyconfig/caddyfile"
)

func validApp() XHTTPApp {
	return XHTTPApp{Listen: "127.0.0.1:7760", GRPC: "127.0.0.1:7761", XHTTP: "127.0.0.1:7762", Fallback: "127.0.0.1:7763", GRPCPrefix: "/grpc/", XHTTPPath: "/transport.js"}
}

func TestSEValidate(t *testing.T) {
	a := validApp()
	if err := a.Validate(); err != nil {
		t.Fatal(err)
	}
	for _, change := range []func(*XHTTPApp){
		func(a *XHTTPApp) { a.Listen = "0.0.0.0:7760" },
		func(a *XHTTPApp) { a.XHTTP = a.Listen },
		func(a *XHTTPApp) { a.GRPC = "192.0.2.1:9000" },
		func(a *XHTTPApp) { a.GRPCPrefix = "/transport.js/grpc/" },
		func(a *XHTTPApp) { a.XHTTPPath = "/a/../b" },
		func(a *XHTTPApp) { a.XHTTPPath = "/x\x00/" },
	} {
		bad := validApp()
		change(&bad)
		if bad.Validate() == nil {
			t.Errorf("accepted invalid app %+v", bad)
		}
	}
	d := caddyfile.NewTestDispenser("se_xhttp 127.0.0.1:7760 {\n grpc 127.0.0.1:7761\n grpc 127.0.0.1:7761\n}")
	if _, err := parseXHTTP(d, nil); err == nil {
		t.Error("accepted duplicate")
	}
}

func TestSEDrain(t *testing.T) {
	origin := func(s string) *httptest.Server {
		return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { fmt.Fprint(w, s) }))
	}
	one, two := origin("old"), origin("new")
	defer one.Close()
	defer two.Close()
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	addr := ln.Addr().String()
	ln.Close()
	start := func(s *httptest.Server) *XHTTPApp {
		a := validApp()
		a.Listen = addr
		a.Fallback = s.Listener.Addr().String()
		a.ctx = caddy.Context{Context: t.Context()}
		if err := a.Start(); err != nil {
			t.Fatal(err)
		}
		return &a
	}
	connect := func() net.Conn {
		c, err := net.DialTimeout("tcp4", addr, 2*time.Second)
		if err != nil {
			t.Fatal(err)
		}
		c.SetDeadline(time.Now().Add(5 * time.Second))
		return c
	}
	check := func(c net.Conn, want string) {
		if _, err := fmt.Fprint(c, "GET / HTTP/1.1\r\nHost: localhost\r\n\r\n"); err != nil {
			t.Fatal(err)
		}
		r, err := http.ReadResponse(bufio.NewReader(c), nil)
		if err != nil {
			t.Fatal(err)
		}
		defer r.Body.Close()
		got, err := io.ReadAll(r.Body)
		if err != nil || string(got) != want {
			t.Fatalf("body %q want %q err %v", got, want, err)
		}
	}
	a := start(one)
	old := connect()
	defer old.Close()
	check(old, "old")
	b := start(two)
	defer b.Stop()
	if err := a.Stop(); err != nil {
		t.Fatal(err)
	}
	check(old, "old")
	next := connect()
	defer next.Close()
	check(next, "new")
}

// Prove that bytes consumed by a preceding L4 matcher survive the handoff.
// The original TCP socket is closed just as it is in layer4.Server.handle.
func TestSEDirectTLS(t *testing.T) {
	origin := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.ProtoMajor != 2 {
			http.Error(w, "need h2", 400)
			return
		}
		w.Header().Set("Trailer", "Grpc-Status")
		_, _ = io.Copy(w, r.Body)
		w.Header().Set("Grpc-Status", "0")
	}))
	origin.Config.Protocols = new(http.Protocols)
	origin.Config.Protocols.SetUnencryptedHTTP2(true)
	origin.Start()
	defer origin.Close()
	certServer := httptest.NewTLSServer(http.NotFoundHandler())
	defer certServer.Close()
	pair := certServer.TLS.Certificates[0]
	key, err := x509.MarshalPKCS8PrivateKey(pair.PrivateKey)
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	certPath, keyPath := dir+"/cert.pem", dir+"/key.pem"
	for path, b := range map[string]*pem.Block{certPath: {Type: "CERTIFICATE", Bytes: pair.Certificate[0]}, keyPath: {Type: "PRIVATE KEY", Bytes: key}} {
		if err := os.WriteFile(path, pem.EncodeToMemory(b), 0600); err != nil {
			t.Fatal(err)
		}
	}
	target := origin.Listener.Addr().String()
	h := &NativeTLS{Certificate: certPath, Key: keyPath, GRPC: target, XHTTP: target, Fallback: target, GRPCPrefix: "/grpc/", XHTTPPath: "/transport.js"}
	if err := h.Provision(caddy.Context{}); err != nil {
		t.Fatal(err)
	}
	defer h.Cleanup()
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer ln.Close()
	roots := x509.NewCertPool()
	roots.AddCert(certServer.Certificate())
	for _, n := range []int{0, 7, 128} {
		errch := make(chan error, 1)
		go func() {
			raw, err := ln.Accept()
			if err != nil {
				errch <- err
				return
			}
			defer raw.Close()
			raw.SetReadDeadline(time.Now().Add(3 * time.Second))
			b := make([]byte, n)
			if _, err = io.ReadFull(raw, b); err != nil {
				errch <- err
				return
			}
			cx := layer4.WrapConnection(raw, b, zap.NewNop())
			errch <- h.Handle(cx, nil)
		}()
		tr := &http.Transport{ForceAttemptHTTP2: true, TLSClientConfig: &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12}}
		client := &http.Client{Transport: tr, Timeout: 5 * time.Second}
		body := bytes.Repeat([]byte{0x42}, 65537)
		resp, err := client.Post("https://"+ln.Addr().String()+"/grpc/Tun", "application/grpc", bytes.NewReader(body))
		if err != nil {
			t.Fatal(n, err)
		}
		if err := <-errch; err != nil {
			t.Fatal(err)
		}
		actual, err := io.ReadAll(resp.Body)
		resp.Body.Close()
		tr.CloseIdleConnections()
		if err != nil || resp.StatusCode != 200 || resp.ProtoMajor != 2 || resp.TLS.NegotiatedProtocol != "h2" || !bytes.Equal(body, actual) || resp.Trailer.Get("Grpc-Status") != "0" {
			t.Fatalf("prefix %d status %d length %d trailers %v error %v", n, resp.StatusCode, len(actual), resp.Trailer, err)
		}
	}
}
