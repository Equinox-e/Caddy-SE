package l4tls

import (
	"bytes"
	"crypto/tls"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"testing"
	"time"

	"github.com/caddyserver/caddy/v2/modules/caddytls"
	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
)

// Use an ordinary TLS client for deterministic record framing. No server,
// private key, system trust store or handshake completion is needed.
func seHello(t testing.TB) []byte {
	t.Helper()
	local, peer := net.Pipe()
	defer local.Close()
	defer peer.Close()
	deadline := time.Now().Add(3 * time.Second)
	local.SetDeadline(deadline)
	peer.SetDeadline(deadline)
	done := make(chan struct{})
	go func() {
		defer close(done)
		c := tls.Client(local, &tls.Config{ServerName: "stage.example", NextProtos: []string{"h2", "http/1.1"}})
		_ = c.Handshake()
	}()
	hdr := make([]byte, 5)
	if _, err := io.ReadFull(peer, hdr); err != nil {
		t.Fatal(err)
	}
	body := make([]byte, int(binary.BigEndian.Uint16(hdr[3:])))
	if _, err := io.ReadFull(peer, body); err != nil {
		t.Fatal(err)
	}
	peer.Close()
	<-done
	return append(hdr, body...)
}

func seTCP(t testing.TB) *net.TCPConn {
	t.Helper()
	l, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	c, err := net.DialTCP("tcp4", nil, l.Addr().(*net.TCPAddr))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { c.Close() })
	peer, err := l.AcceptTCP()
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { peer.Close() })
	return peer
}

func seMatcher(pattern string) layer4.MatcherSet {
	names := caddytls.MatchServerName{pattern}
	return layer4.MatcherSet{&MatchTLS{logger: zap.NewNop(), matchers: []caddytls.ConnectionMatcher{&names}}}
}

func seSplit(h []byte, n int) []byte {
	var wire []byte
	for _, part := range [][]byte{h[5 : 5+n], h[5+n:]} {
		wire = append(wire, h[:3]...)
		wire = binary.BigEndian.AppendUint16(wire, uint16(len(part)))
		wire = append(wire, part...)
	}
	return wire
}

func TestSEPrefetchedHello(t *testing.T) {
	h := seHello(t)
	// A matcher must leave every byte intact, even the start of the next record.
	for _, raw := range [][]byte{h, seSplit(h, 1), seSplit(h, 4), seSplit(h, len(h)-6)} {
		wire := append(bytes.Clone(raw), 0x17, 3, 3, 0, 1, 7)
		src := bytes.Clone(wire)
		cx := layer4.WrapConnection(seTCP(t), src, zap.NewNop())
		for i, name := range []string{"other.example", "*.example", "STAGE.EXAMPLE"} {
			ok, err := seMatcher(name).Match(cx)
			if err != nil || ok != (i != 0) {
				t.Fatalf("matcher %s: %v %v", name, ok, err)
			}
			peer, _ := cx.Replacer().Get(tlsServerNameReplKey)
			if peer != "stage.example" {
				t.Fatalf("name %q", peer)
			}
			if !bytes.Equal(cx.MatchingBytes(), wire) {
				t.Fatal("matcher changed buffered data")
			}
		}
		dst := make([]byte, len(wire))
		if _, err := io.ReadFull(cx, dst); err != nil || !bytes.Equal(dst, wire) || len(cx.MatchingBytes()) != 0 {
			t.Fatal("replay", err)
		}
	}
	for _, n := range []int{0, 1, 4, 5, 8, 9, len(h) - 1} {
		cx := layer4.WrapConnection(seTCP(t), h[:n], zap.NewNop())
		ok, err := seMatcher("stage.example").Match(cx)
		if ok || !errors.Is(err, layer4.ErrConsumedAllPrefetchedBytes) || len(cx.MatchingBytes()) != n {
			t.Fatalf("incomplete prefix %d: %v %v", n, ok, err)
		}
	}
}

func TestSEDirectHelloConsumesRecord(t *testing.T) {
	h := seHello(t)
	cx := layer4.WrapConnection(seTCP(t), h, zap.NewNop())
	ok, err := seMatcher("stage.example")[0].Match(cx)
	if err != nil || !ok || len(cx.MatchingBytes()) != 0 {
		t.Fatal("direct read must advance", ok, err)
	}
}

func TestSEPatternPlaceholders(t *testing.T) {
	t.Setenv("SE_TEST_SNI_HOST", "stage.example")
	cases := []struct {
		name string
		want bool
	}{
		{"{env.SE_TEST_SNI_HOST}", true}, {"{env.SE_TEST_SNI_HOST}.other", false},
		{"stage.example", true}, {"*.example", true}, {"*.invalid", false},
	}
	for _, tc := range cases {
		m := caddytls.MatchServerName{"first.invalid", tc.name}
		if m.Match(&tls.ClientHelloInfo{ServerName: "stage.example"}) != tc.want {
			t.Errorf("pattern %q", tc.name)
		}
	}
}

func BenchmarkSEMatchSNI(b *testing.B) {
	raw := seHello(b)
	cx := layer4.WrapConnection(seTCP(b), raw, zap.NewNop())
	routes := []layer4.MatcherSet{seMatcher("other.example"), seMatcher("site.example"), seMatcher("stage.example")}
	b.ReportAllocs()
	b.SetBytes(int64(len(raw)))
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		for j, route := range routes {
			ok, err := route.Match(cx)
			if err != nil || ok != (j == 2) {
				b.Fatal(j, ok, err)
			}
		}
	}
}

type seWrappedConn struct{ net.Conn }

type seInspectTail struct{ seen byte }

func (m *seInspectTail) Match(hello *tls.ClientHelloInfo) bool {
	var b [1]byte
	n, err := hello.Conn.Read(b[:])
	m.seen = b[0]
	return n == 1 && err == nil
}

func TestSECustomMatcherReadsNextByte(t *testing.T) {
	wire := append(seHello(t), 0x17)
	cx := layer4.WrapConnection(seTCP(t), wire, zap.NewNop())
	inspector := new(seInspectTail)
	routes := layer4.MatcherSet{&MatchTLS{logger: zap.NewNop(), matchers: []caddytls.ConnectionMatcher{inspector}}}
	if ok, err := routes.Match(cx); err != nil || !ok || inspector.seen != 0x17 || !bytes.Equal(cx.MatchingBytes(), wire) {
		t.Fatalf("custom matcher got %#x after handshake, ok=%t err=%v", inspector.seen, ok, err)
	}
}

func TestSESameSNIAsWrappedReader(t *testing.T) {
	h := seHello(t)
	tcp := seTCP(t)
	// The wrapped path always goes through io.ReadFull.
	expected := seWrappedConn{tcp}
	matcher := seMatcher("stage.example")
	for i := 0; i < len(h); i++ {
		fast := layer4.WrapConnection(tcp, h[:i], zap.NewNop())
		slow := layer4.WrapConnection(expected, h[:i], zap.NewNop())
		got, ge := matcher.Match(fast)
		want, we := matcher.Match(slow)
		if got != want || ge != we || !bytes.Equal(fast.MatchingBytes(), slow.MatchingBytes()) {
			t.Fatalf("prefix %d: %t %v vs %t %v", i, got, ge, want, we)
		}
	}
	for _, wire := range [][]byte{h, seSplit(h, 1), seSplit(h, 6), append(bytes.Clone(h), 0x17)} {
		fast := layer4.WrapConnection(tcp, wire, zap.NewNop())
		slow := layer4.WrapConnection(expected, wire, zap.NewNop())
		got, ge := matcher.Match(fast)
		want, we := matcher.Match(slow)
		if !got || got != want || ge != nil || we != nil {
			t.Fatalf("match %v %v %v %v", got, ge, want, we)
		}
		for _, key := range []string{tlsServerNameReplKey, tlsVersionReplKey} {
			a, aok := fast.Replacer().Get(key)
			b, bok := slow.Replacer().Get(key)
			if !aok || !bok || a != b {
				t.Fatalf("placeholder %s: %v vs %v", key, a, b)
			}
		}
	}
}

func TestSEHelloRoutingFields(t *testing.T) {
	raw := seHello(t)[5:]
	ref := parseRawClientHello(raw)
	if ref.ServerName != "stage.example" || len(ref.SupportedProtos) != 2 || len(ref.CipherSuites) == 0 ||
		len(ref.SupportedVersions) == 0 || len(ref.Extensions) == 0 || len(ref.SignatureSchemes) == 0 {
		t.Fatal("expected a full ClientHello with SNI, ALPN and TLS metadata")
	}
	check := func(b []byte) {
		t.Helper()
		want := parseRawClientHello(b)
		got := readClientHello(b, true)
		if got.ServerName != want.ServerName || got.Version != want.Version {
			t.Fatalf("length %d: routing fields %q/%d, expected %q/%d", len(b), got.ServerName, got.Version, want.ServerName, want.Version)
		}
		if len(got.CipherSuites)+len(got.Extensions)+len(got.SupportedProtos)+len(got.SignatureSchemes)+
			len(got.SupportedVersions)+len(got.SupportedCurves)+len(got.KeyShares)+len(got.PSKIdentities)+
			len(got.PSKBinders)+len(got.SupportedSchemesCert) != 0 {
			t.Fatal("unexpected list in routing mode")
		}
	}
	for i := 0; i <= len(raw); i++ {
		check(raw[:i])
	}
	// The compact result must not borrow the name from the replay buffer.
	hello := readClientHello(raw, true)
	clear(raw)
	if hello.ServerName != ref.ServerName {
		t.Fatal("retained a view of the connection buffer")
	}
}

func TestSEHelloRoutingWithoutSNI(t *testing.T) {
	// An ordinary legacy ClientHello without an extensions block.
	body := append([]byte{3, 3}, make([]byte, 32)...)
	body = append(body, 0, 0, 2, 0, 47, 1, 0)
	raw := append([]byte{1, 0, 0, byte(len(body))}, body...)
	got, want := readClientHello(raw, true), parseRawClientHello(raw)
	if got.ServerName != "" || got.Version != tls.VersionTLS12 || got.Version != want.Version || len(want.SupportedVersions) == 0 {
		t.Fatal("lost the legacy version or inferred a name")
	}
}
