//go:build linux && se_ready

package l4proxy

import (
	"bytes"
	"io"
	"net"
	"path/filepath"
	"testing"
	"time"

	"github.com/mholt/caddy-l4/layer4"
	"github.com/pires/go-proxyproto"
	"go.uber.org/zap"
)

func TestReadyUnixStream(t *testing.T) {
	client, down := fastPair(t)
	path := filepath.Join(t.TempDir(), "x.sock")
	addr := &net.UnixAddr{Name: path, Net: "unix"}
	l, err := net.ListenUnix("unix", addr)
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	up, err := net.DialUnix("unix", nil, addr)
	if err != nil {
		t.Fatal(err)
	}
	defer up.Close()
	back, err := l.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	defer back.Close()
	for _, c := range []*net.UnixConn{back, up} {
		if err := c.SetDeadline(time.Now().Add(4 * time.Second)); err != nil {
			t.Fatal(err)
		}
	}
	pre := []byte("matched")
	cx := layer4.WrapConnection(down, pre, zap.NewNop())
	h := &Handler{logger: zap.NewNop()}
	hdr := proxyproto.HeaderProxyFromAddrs(2, down.RemoteAddr(), down.LocalAddr())
	hdr.Command = proxyproto.PROXY
	if _, err := hdr.WriteTo(up); err != nil {
		t.Fatal(err)
	}
	done := make(chan bool, 1)
	go func() { done <- h.tryReadyRelay(cx, []net.Conn{up}) }()
	payload := bytes.Repeat([]byte{7, 2, 1}, 24000)
	if _, err := client.Write(payload); err != nil {
		t.Fatal(err)
	}
	if err := client.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	b, err := io.ReadAll(back)
	expected, e := hdr.Format()
	if err != nil || e != nil || !bytes.Equal(b, append(append(expected, pre...), payload...)) {
		t.Fatalf("bad stream, len=%d %v %v", len(b), err, e)
	}
	if _, err := back.Write(payload); err != nil {
		t.Fatal(err)
	}
	if err := back.CloseWrite(); err != nil {
		t.Fatal(err)
	}
	b, err = io.ReadAll(client)
	if err != nil || !bytes.Equal(b, payload) {
		t.Fatalf("bad reply length %d %v", len(b), err)
	}
	select {
	case ok := <-done:
		if !ok {
			t.Fatal("skipped")
		}
	case <-time.After(5 * time.Second):
		t.Fatal("deadline")
	}
}
func TestReadyUnixPacketNotStream(t *testing.T) {
	c, e := net.ListenUnixgram("unixgram", &net.UnixAddr{Name: filepath.Join(t.TempDir(), "d"), Net: "unixgram"})
	if e != nil {
		t.Fatal(e)
	}
	defer c.Close()
	if _, ok := relayStream(c); ok {
		t.Fatal("unixgram must retain packet semantics")
	}
}

func TestReadyUnixDynamicAddress(t *testing.T) {
	path := filepath.Join(t.TempDir(), "target.sock")
	listener, err := net.ListenUnix("unix", &net.UnixAddr{Name: path, Net: "unix"})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	_, down := fastPair(t)
	cx := layer4.WrapConnection(down, nil, zap.NewNop())
	cx.Replacer().Set("test.socket", path)
	upstream := &Upstream{peers: []*peer{{dialAddr: "unix/{test.socket}"}}}
	h := &Handler{logger: zap.NewNop(), proxyProtocolVersion: 2}
	conns, err := h.dialPeers(upstream, cx.Replacer(), cx)
	if err != nil {
		t.Fatal(err)
	}
	defer conns[0].Close()
	conn, err := listener.AcceptUnix()
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	if err = conn.SetReadDeadline(time.Now().Add(2 * time.Second)); err != nil {
		t.Fatal(err)
	}
	expected := proxyproto.HeaderProxyFromAddrs(2, down.RemoteAddr(), down.LocalAddr())
	expected.Command = proxyproto.PROXY
	want, err := expected.Format()
	if err != nil {
		t.Fatal(err)
	}
	got := make([]byte, len(want))
	if _, err = io.ReadFull(conn, got); err != nil || !bytes.Equal(got, want) {
		t.Fatalf("incorrect PROXY header: %v", err)
	}
}
