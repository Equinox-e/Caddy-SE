//go:build linux && cgo && se_xhttp

package main

import (
	"strings"
	"testing"
)

func TestSELocalOrigins(t *testing.T) {
	for _, tc := range [][2]string{
		{"unix//run/grpc.sock", "unix//run/xhttp.sock"},
		{"127.0.0.1:7761", "unix//run/xhttp.sock"},
		{"unix//" + strings.Repeat("a", 106), "127.0.0.1:7762"},
	} {
		a := validApp()
		a.GRPC = tc[0]
		a.XHTTP = tc[1]
		if e := a.Validate(); e != nil {
			t.Fatal(e)
		}
		a.Listen = ""
		if e := a.validateRoutes(); e != nil {
			t.Fatal(e)
		}
	}
	for _, bad := range []string{"unix/", "unix/relative", "unix//", "unix///s", "unix//a//b", "unix//./s", "unix//a/../b", "unix//sock|666", "unix//a\nb", "unix//a\x00b", "unix//a{b}", "unix//a\\b", "unix//x/", "unix//\xff", "unix//" + strings.Repeat("b", 107), "unix/@socket", "0.0.0.0:9000"} {
		for _, i := range []int{0, 1} {
			a := validApp()
			if i == 0 {
				a.GRPC = bad
			} else {
				a.XHTTP = bad
			}
			if a.Validate() == nil {
				t.Errorf("accepted origin %q", bad)
			}
		}
	}
	for _, i := range []int{0, 1} {
		a := validApp()
		if i == 0 {
			a.Listen = "unix//tmp/listen.sock"
		} else {
			a.Fallback = "unix//tmp/fallback.sock"
		}
		if a.Validate() == nil {
			t.Fatal("origin syntax applied outside origin routes")
		}
	}
}
