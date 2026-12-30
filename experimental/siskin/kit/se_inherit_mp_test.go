//go:build linux && amd64 && cgo && se_nonblocking

package l4proxy

import (
	"context"
	"errors"
	"net"
	"testing"
	"time"

	"github.com/caddyserver/caddy/v2"
	"github.com/mholt/caddy-l4/layer4"
	"golang.org/x/sys/unix"
)

func seKeepState(t *testing.T, addr caddy.NetworkAddress, mode int, multipath bool) [7]int {
	t.Helper()
	count := 0
	var protos []int
	list, e := layer4.SEKeepProbe(context.Background(), addr, mode, &count, &protos)
	if e != nil {
		if addr.Network == "tcp6" && (errors.Is(e, unix.EADDRNOTAVAIL) || errors.Is(e, unix.EAFNOSUPPORT)) {
			t.Skipf("IPv6 disabled: %v", e)
		}
		t.Fatal(e)
	}
	if len(list) != 1 {
		t.Fatal(len(list))
	}
	l := list[0].(net.Listener)
	defer l.Close()
	if count != len(protos) || count != min(mode, 1) {
		t.Fatal(mode, count)
	}
	var expected [7]int
	for i := 0; i < 5; i++ {
		d := net.Dialer{Timeout: 2 * time.Second}
		d.SetMultipathTCP(multipath)
		out, e := d.DialContext(context.Background(), addr.Network, l.Addr().String())
		if e != nil {
			t.Fatal(e)
		}
		c, e := l.Accept()
		if e != nil {
			out.Close()
			t.Fatal(e)
		}
		p := c.(*net.TCPConn)
		f, e := p.SyscallConn()
		if e != nil {
			t.Fatal(e)
		}
		var got [7]int
		var failure error
		e = f.Control(func(fd uintptr) {
			for j, opt := range [][2]int{
				{unix.SOL_SOCKET, unix.SO_KEEPALIVE},
				{unix.IPPROTO_TCP, unix.TCP_KEEPIDLE},
				{unix.IPPROTO_TCP, unix.TCP_KEEPINTVL},
				{unix.IPPROTO_TCP, unix.TCP_KEEPCNT},
				{unix.IPPROTO_TCP, unix.TCP_NODELAY},
				{unix.SOL_SOCKET, unix.SO_PROTOCOL},
			} {
				got[j], failure = unix.GetsockoptInt(int(fd), opt[0], opt[1])
				if failure != nil {
					return
				}
			}
		})
		neg, err := p.MultipathTCP()
		if err != nil {
			t.Fatal(err)
		}
		if neg {
			got[6] = 1
		}
		if i == 0 {
			expected = got
		}
		if got != expected || e != nil || failure != nil {
			t.Fatal(got, expected, e, failure)
		}
		if e = p.SetKeepAlive(false); e != nil {
			t.Fatal(e)
		}
		p.Close()
		out.Close()
	}
	if multipath {
		t.Logf("%s multipath=%d controls=%v accepted=%v", addr.Network, mode, protos, expected)
	} else {
		t.Logf("%s mode=%d listener controls=%v accepted=%v", addr.Network, mode, protos, expected[:6])
	}
	return expected
}
func seKeepFamily(t *testing.T, network, host string) {
	t.Helper()
	a := caddy.NetworkAddress{Network: network, Host: host}
	ref := seKeepState(t, a, 0, false)
	if (ref[5] != unix.IPPROTO_TCP && ref[5] != unix.IPPROTO_MPTCP) || ref != [7]int{1, 15, 15, 9, 1, ref[5], 0} {
		t.Fatal(ref)
	}
	var proto []int
	var count int
	denied, err := layer4.SEKeepProbe(context.Background(), a, 4, &count, &proto)
	if len(denied) != 0 || err == nil || count != len(proto) || !(len(proto) == 1 && proto[0] == unix.IPPROTO_TCP || len(proto) == 2 && proto[0] == unix.IPPROTO_MPTCP && proto[1] == unix.IPPROTO_TCP) {
		t.Fatalf("unprotected option failure: %v %v %d %d", proto, err, len(denied), count)
	}
	t.Logf("%s unguarded rejects=%v", network, proto)
	for _, mode := range []int{1, 2, 3} {
		got := seKeepState(t, a, mode, false)
		if got != ref {
			t.Fatal(mode, got, ref)
		}
		t.Log(network, mode, got)
	}
	mp := seKeepState(t, a, 0, true)
	if mp[5] != unix.IPPROTO_TCP && mp[5] != unix.IPPROTO_MPTCP || mp != [7]int{1, 15, 15, 9, 1, mp[5], mp[6]} {
		t.Fatal(mp)
	}
	for _, mode := range []int{1, 2, 3} {
		got := seKeepState(t, a, mode, true)
		if got != mp {
			t.Fatalf("multipath mode=%d: %v, want %v", mode, got, mp)
		}
	}
}
func TestSEInheritIPv4(t *testing.T) { seKeepFamily(t, "tcp4", "127.0.0.1") }
func TestSEInheritIPv6(t *testing.T) { seKeepFamily(t, "tcp6", "::1") }
func TestSEInheritTCP(t *testing.T)  { seKeepFamily(t, "tcp", "127.0.0.1") }
func TestSEInheritCancel(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	count := 0
	_, e := layer4.SEKeepProbe(ctx, caddy.NetworkAddress{Network: "tcp4", Host: "127.0.0.1"}, 1, &count, nil)
	if !errors.Is(e, context.Canceled) || count != 0 {
		t.Fatal(e, count)
	}
}
func TestSEInheritOther(t *testing.T) {
	a := caddy.NetworkAddress{Network: "udp4", Host: "127.0.0.1"}
	count := 0
	list, e := layer4.SEKeepProbe(context.Background(), a, 1, &count, nil)
	if e != nil {
		t.Fatal(e)
	}
	defer list[0].(net.PacketConn).Close()
	if count != 0 || len(list) != 1 {
		t.Fatal(count, len(list))
	}
}
