//go:build linux && native_http_research

package vpnruntime

import (
	"bytes"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"math/big"
	"os"
	"path/filepath"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

func nativeTLSFixture(t *testing.T, name string, serial int64) ([]byte, []byte) {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	template := &x509.Certificate{
		SerialNumber: big.NewInt(serial),
		NotBefore:    now.Add(-time.Hour),
		NotAfter:     now.Add(time.Hour),
		DNSNames:     []string{name},
	}
	certDER, err := x509.CreateCertificate(rand.Reader, template, template, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	keyDER, err := x509.MarshalPKCS8PrivateKey(key)
	if err != nil {
		t.Fatal(err)
	}
	return pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: certDER}),
		pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: keyDER})
}

func TestNativeHTTPSPlansSealedCertificateRotation(t *testing.T) {
	dir := t.TempDir()
	certFile, keyFile := filepath.Join(dir, "cert.pem"), filepath.Join(dir, "key.pem")
	writePair := func(serial int64) {
		t.Helper()
		cert, key := nativeTLSFixture(t, "bench.local", serial)
		if err := os.WriteFile(certFile, cert, 0600); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(keyFile, key, 0600); err != nil {
			t.Fatal(err)
		}
	}
	writePair(1)
	input := []byte(`{
		"apps":{
			"tls":{"certificates":{"load_files":[{"certificate":CERTIFICATE,"key":PRIVATEKEY}]}},
			"http":{"servers":{"secure":{
				"listen":["127.0.0.1:443"],"protocols":["h1"],"automatic_https":{"disable":true},
				"tls_connection_policies":[{"protocol_min":"tls1.3","protocol_max":"tls1.3"}],
				"routes":[{"handle":[{"handler":"reverse_proxy","upstreams":[{"dial":"127.0.0.1:8080"}]}]}]
			}}}
		}
	}`)
	for marker, value := range map[string]string{"CERTIFICATE": certFile, "PRIVATEKEY": keyFile} {
		quoted, err := json.Marshal(value)
		if err != nil {
			t.Fatal(err)
		}
		input = bytes.ReplaceAll(input, []byte(marker), quoted)
	}
	residual, routes, err := compileManagedNativeHTTP(input, true, false)
	if err != nil || len(routes) != 1 || routes[0].tls.certificate != certFile || bytes.Contains(residual, []byte("load_files")) {
		t.Fatalf("native HTTPS selection: routes=%d, err=%v", len(routes), err)
	}
	certificate, key, err := routes[0].tls.snapshot()
	if err != nil {
		t.Fatal(err)
	}
	defer certificate.Close()
	defer key.Close()
	for _, file := range []*os.File{certificate, key} {
		seals, err := unix.FcntlInt(file.Fd(), unix.F_GET_SEALS, 0)
		if err != nil || seals&unix.F_SEAL_WRITE == 0 {
			t.Fatalf("expected sealed credential: seals=%d, err=%v", seals, err)
		}
	}
	writePair(2)
	if _, _, err := routes[0].tls.snapshot(); err == nil {
		t.Fatal("credential changed after planning")
	}
	updated, rotated, err := compileManagedNativeHTTP(input, true, false)
	if err != nil || len(rotated) != 1 || !bytes.Equal(updated, residual) || rotated[0] == routes[0] {
		t.Fatalf("certificate-only rotation lost: routes=%d, err=%v", len(rotated), err)
	}

	h2 := bytes.Replace(input, []byte(`"h1"`), []byte(`"h2"`), 1)
	updated, h2Routes, err := compileManagedNativeHTTP(h2, false, true)
	if err != nil || len(h2Routes) != 1 || !bytes.Equal(updated, residual) || h2Routes[0].tls.protocol != "h2" {
		t.Fatalf("native HTTP/2 selection: routes=%+v, err=%v", h2Routes, err)
	}
	for _, test := range []struct {
		data      []byte
		available bool
	}{{input, false}, {h2, true}} {
		output, routes, err := compileManagedNativeHTTP(test.data, test.available, false)
		if err != nil || len(routes) != 0 || !bytes.Equal(output, test.data) {
			t.Fatalf("TLS fallback changed the submitted config: routes=%d, err=%v", len(routes), err)
		}
	}
}
