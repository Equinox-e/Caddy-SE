//go:build linux && cgo && se_xhttp

package main

import (
	"bufio"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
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
