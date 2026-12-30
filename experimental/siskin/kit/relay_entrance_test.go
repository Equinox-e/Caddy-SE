//go:build linux && amd64 && se_ready && se_nonblocking && cgo

package l4proxy

import (
	"bytes"
	"github.com/pires/go-proxyproto"
	"go.uber.org/zap"
	"net"
	"testing"
)

func TestSEHeaderIdentity(t *testing.T) {
	var scratch [52]byte
	calls := 0
	for n := 0; n < 512; n++ {
		v4a := net.IPv4(192, 0, 2, byte(n))
		v4b := net.IPv4(198, 51, 100, byte(n+5))
		v6a := net.ParseIP("2001:db8:1::1")
		v6b := net.ParseIP("2001:db8:2::7")
		v6a[13] = byte(n)
		v6b[15] = byte(n + 17)
		for _, q := range [][2]net.IP{{v6a, v6b}, {v4a, v4b}, {v4a.To4(), v4b}, {v4a, v4b.To4()}, {v4a.To4(), v4b.To4()}} {
			a, b := &net.TCPAddr{IP: q[0], Port: (n * 217) % 65536}, &net.TCPAddr{IP: q[1], Port: 65535 - (n*53)%65536}
			if len(a.IP) == 16 {
				a.Zone = "example"
			}
			sample := proxyproto.HeaderProxyFromAddrs(2, a, b)
			sample.Command = proxyproto.PROXY
			expected, e := sample.Format()
			if e != nil {
				t.Fatal(e)
			}
			actual := seTCPHeader(&scratch, a, b)
			if !bytes.Equal(actual, expected) || cap(actual) != len(expected) {
				t.Fatal(n, len(expected), expected, actual)
			}
			calls++
		}
	}
	if calls != 2560 {
		t.Fatal(calls)
	}
}

func TestSEHeaderOther(t *testing.T) {
	var scratch [52]byte
	v4 := &net.TCPAddr{IP: net.IPv4(192, 0, 2, 11), Port: 443}
	v6 := &net.TCPAddr{IP: net.ParseIP("2001:db8::11"), Port: 80}
	for _, addr := range []net.Addr{nil, (*net.TCPAddr)(nil), &net.TCPAddr{}, v6, &net.TCPAddr{IP: v4.IP, Port: -1}, &net.TCPAddr{IP: v4.IP, Port: 65536}, &net.UDPAddr{IP: v4.IP, Port: 443}, &net.TCPAddr{IP: net.IP{1, 2}}, &net.UnixAddr{Name: "x", Net: "unix"}} {
		if seTCPHeader(&scratch, addr, v4) != nil || seTCPHeader(&scratch, v4, addr) != nil {
			t.Fatal(addr)
		}
	}
}

func TestSEHeaderAllocs(t *testing.T) {
	a, b := &net.TCPAddr{IP: net.IPv4(192, 0, 2, 1), Port: 443}, &net.TCPAddr{IP: net.IPv4(198, 51, 100, 2), Port: 65535}
	old := testing.AllocsPerRun(100, func() {
		h := proxyproto.HeaderProxyFromAddrs(2, a, b)
		h.Command = proxyproto.PROXY
		res, e := h.Format()
		if e != nil || len(res) != 28 {
			panic("header")
		}
	})
	cur := testing.AllocsPerRun(100, func() {
		var scratch [52]byte
		if len(seTCPHeader(&scratch, a, b)) != 28 {
			panic("header")
		}
	})
	t.Logf("header allocations original=%.2f bounded=%.2f", old, cur)
	if cur > old {
		t.Fatal("allocations")
	}
}

func TestSEHeaderSwitch(t *testing.T) {
	for arg, want := range map[string]bool{"": false, "1": true, "0": false, "01": false, "on": false, "yes": false} {
		t.Setenv("CADDY_SE_EXPERIMENT_COMPACT_PP2", arg)
		b, e := newSEBatch("/not-used", zap.NewNop())
		if e != nil {
			t.Fatal(e)
		}
		b.mu.Lock()
		b.closed = true
		b.mu.Unlock()
		b.notify()
		<-b.done
		if b.compactHeader != want {
			t.Fatalf("setting %q", arg)
		}
	}
}
