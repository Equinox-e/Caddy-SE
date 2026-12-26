package caddytls

import (
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"math/big"
	"net"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/caddyserver/certmagic"
	"go.uber.org/zap"
)

type sePolicyConn struct{ net.Conn }

func (*sePolicyConn) LocalAddr() net.Addr { return &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 443} }
func (*sePolicyConn) RemoteAddr() net.Addr {
	return &net.TCPAddr{IP: net.IPv4(127, 0, 0, 2), Port: 12345}
}

func sePolicyFixture(t testing.TB, serial int64) *AutomationPolicy {
	t.Helper()
	var cfg *certmagic.Config
	logger := zap.NewNop()
	cache := certmagic.NewCache(certmagic.CacheOptions{Logger: logger, GetConfigForCert: func(certmagic.Certificate) (*certmagic.Config, error) { return cfg, nil }})
	t.Cleanup(cache.Stop)
	cfg = certmagic.New(cache, certmagic.Config{Logger: logger, Storage: &certmagic.FileStorage{Path: t.TempDir()}})
	cfg.OCSP.DisableStapling = true
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	leaf := &x509.Certificate{SerialNumber: big.NewInt(serial), DNSNames: []string{"site.example", "localhost"}, NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(48 * time.Hour), KeyUsage: x509.KeyUsageDigitalSignature, ExtKeyUsage: []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
	der, err := x509.CreateCertificate(rand.Reader, leaf, leaf, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	if _, err = cfg.CacheUnmanagedTLSCertificate(context.Background(), tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}, []string{"current"}); err != nil {
		t.Fatal(err)
	}
	return &AutomationPolicy{magic: cfg}
}

func sePolicyHello(name string) *tls.ClientHelloInfo {
	return &tls.ClientHelloInfo{Conn: &sePolicyConn{}, ServerName: name, SupportedVersions: []uint16{tls.VersionTLS13}, SignatureSchemes: []tls.SignatureScheme{tls.ECDSAWithP256AndSHA256}}
}

func TestSEPolicySelection(t *testing.T) {
	a, b := sePolicyFixture(t, 1), sePolicyFixture(t, 2)
	app := &TLS{Automation: &AutomationConfig{defaultPublicAutomationPolicy: a}}
	getter := new(ConnectionPolicy).certificateGetter(app)
	check := func(f func(*tls.ClientHelloInfo) (*tls.Certificate, error), name string, want int64) {
		t.Helper()
		cert, err := f(sePolicyHello(name))
		if want == 0 {
			if err == nil {
				t.Fatalf("unexpected certificate for %q", name)
			}
			return
		}
		if err != nil || cert == nil || cert.Leaf == nil || cert.Leaf.SerialNumber.Int64() != want {
			t.Fatalf("wrong policy for %q, want %d, err=%v", name, want, err)
		}
	}
	check(getter, "site.example", 1)
	check(getter, "localhost", 1)
	app.Automation.defaultInternalAutomationPolicy = b
	check(getter, "localhost", 2)
	app.Automation.defaultInternalAutomationPolicy = nil
	// A rebuilt policy must take effect without recreating the callback.
	a.magic = b.magic
	check(getter, "site.example", 2)
	overridden := &ConnectionPolicy{DefaultSNI: "site.example", FallbackSNI: "site.example"}
	override := overridden.certificateGetter(app)
	check(override, "", 2)
	check(override, "other.example", 2)
	check(getter, "other.example", 0)
	selected := &ConnectionPolicy{CertSelection: &CustomCertSelectionPolicy{AnyTag: []string{"missing"}}}
	check(selected.certificateGetter(app), "site.example", 0)
	check(getter, "site.example", 2)
	if a.magic.DefaultServerName != "" || a.magic.FallbackServerName != "" || a.magic.CertSelection != nil {
		t.Fatal("shared policy was modified")
	}
	a.magic.FallbackServerName = "site.example"
	check(getter, "other.example", 0)
	if a.magic.FallbackServerName != "site.example" {
		t.Fatal("fallback overwritten")
	}
}

type seHandshakeHook struct{}
type seContextKey struct{}

func (seHandshakeHook) HandshakeContext(h *tls.ClientHelloInfo) (context.Context, error) {
	if h.ServerName == "reject.example" {
		return nil, errors.New("rejected by hook")
	}
	return context.WithValue(context.Background(), seContextKey{}, h.ServerName), nil
}

func TestSEPolicyConcurrentContext(t *testing.T) {
	a := sePolicyFixture(t, 1)
	a.magic.OnEvent = func(ctx context.Context, event string, data map[string]any) error {
		if event == "tls_get_certificate" && (ctx == nil || ctx.Value(seContextKey{}) != "site.example") {
			return errors.New("wrong handshake context")
		}
		return nil
	}
	app := &TLS{Automation: &AutomationConfig{defaultPublicAutomationPolicy: a}}
	getter := (&ConnectionPolicy{handshakeContext: seHandshakeHook{}}).certificateGetter(app)
	var wg sync.WaitGroup
	start := make(chan struct{})
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-start
			for j := 0; j < 64; j++ {
				if (i+j)%2 == 0 {
					if cert, err := getter(sePolicyHello("reject.example")); err == nil || cert != nil || !strings.Contains(err.Error(), "rejected by hook") {
						t.Errorf("rejection lost: %v", err)
						return
					}
				} else if cert, err := getter(sePolicyHello("site.example")); err != nil || cert == nil {
					t.Errorf("valid handshake failed: %v", err)
					return
				}
			}
		}()
	}
	close(start)
	wg.Wait()
}

func BenchmarkSEPolicyCached(b *testing.B) {
	a := sePolicyFixture(b, 1)
	app := &TLS{Automation: &AutomationConfig{defaultPublicAutomationPolicy: a}}
	getter := new(ConnectionPolicy).certificateGetter(app)
	h := sePolicyHello("site.example")
	b.ReportAllocs()
	for b.Loop() {
		if cert, err := getter(h); err != nil || cert == nil {
			b.Fatal(err)
		}
	}
}
