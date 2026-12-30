//go:build linux && amd64

package trusted_test

import (
	"bytes"
	"crypto/x509"
	"encoding/pem"
	"fmt"
	"os"
	"reflect"
	"runtime"
	"runtime/debug"
	"sync"
	"testing"
	"time"

	_ "golang.org/x/crypto/x509roots/fallback"
	"golang.org/x/crypto/x509roots/fallback/bundle"
)

// Each mode must run in a new process. The only local anchor we add in
// tests is the fixture. The test makes no external network requests.
func TestSETrust(t *testing.T) {
	fixture, err := os.ReadFile(os.Getenv("SE_FIXTURE"))
	if err != nil {
		t.Fatal(err)
	}
	blk, _ := pem.Decode(fixture)
	if blk == nil {
		t.Fatal("missing certificate")
	}
	cert, err := x509.ParseCertificate(blk.Bytes)
	if err != nil {
		t.Fatal(err)
	}
	mode := os.Getenv("SE_TEST_MODE")
	forced := mode == "force" || mode == "empty" || mode == "invalid" || mode == "missing"
	if !forced && mode != "file" && mode != "dir" && mode != "default" {
		t.Fatal("bad mode")
	}
	if mode != "default" {
		if os.Getenv("SSL_CERT_FILE") == "" || os.Getenv("SSL_CERT_DIR") == "" {
			t.Fatal("paths missing")
		}
	}
	debug.FreeOSMemory()
	var initial runtime.MemStats
	runtime.ReadMemStats(&initial)
	// Exercise the first system pool selection concurrently.
	var pools [24]*x509.CertPool
	var errors [24]error
	var w sync.WaitGroup
	ready := make(chan struct{})
	for i := range pools {
		w.Add(1)
		go func() { defer w.Done(); <-ready; pools[i], errors[i] = x509.SystemCertPool() }()
	}
	close(ready)
	w.Wait()
	for i, err := range errors {
		if err != nil || pools[i] == nil || !pools[i].Equal(pools[0]) {
			t.Fatalf("pool %d differs %v", i, err)
		}
	}
	local := x509.NewCertPool()
	local.AddCert(cert)
	expected := x509.NewCertPool()
	var constrained, n int
	for c := range bundle.Roots() {
		cr, e := x509.ParseCertificate(c.Certificate)
		if e != nil {
			t.Fatal(e)
		}
		n++
		if c.Constraint == nil {
			expected.AddCert(cr)
		} else {
			expected.AddCertWithConstraint(cr, c.Constraint)
			constrained++
		}
	}
	if constrained == 0 || n < 1 {
		t.Fatal("no constrained anchors checked")
	}
	sys := pools[0]
	if forced {
		if !expected.Equal(sys) || !reflect.DeepEqual(expected.Subjects(), sys.Subjects()) {
			t.Fatal("embedded roots differ")
		}
	} else if mode != "default" && (!sys.Equal(local) || !reflect.DeepEqual(local.Subjects(), sys.Subjects())) {
		t.Fatal("local root was not selected")
	}
	if sys.Equal(local) != (!forced && mode != "default") {
		t.Fatal("selection mismatch")
	}
	// The certificate is valid for localhost only in the relevant test.
	when := cert.NotBefore.Add(time.Second)
	verify := func(roots *x509.CertPool, host string, at time.Time, want bool) {
		_, err := cert.Verify(x509.VerifyOptions{Roots: roots, DNSName: host, CurrentTime: at})
		if (err == nil) != want {
			t.Fatalf("unexpected verification result %s err=%v", host, err)
		}
	}
	verify(nil, "localhost", when, !forced && mode != "default")
	verify(nil, "invalid.test", when, false)
	verify(local, "localhost", when, true)
	verify(local, "invalid.test", when, false)
	verify(local, "localhost", cert.NotAfter.Add(time.Second), false)
	verify(expected, "localhost", when, false)
	var duplicate bool
	func() {
		defer func() { duplicate = recover() != nil }()
		x509.SetFallbackRoots(local)
	}()
	if !duplicate {
		t.Fatal("duplicate registration succeeded")
	}
	if !bytes.Equal(blk.Bytes, cert.Raw) {
		t.Fatal("fixture changed")
	}
	fmt.Println("TRUST", mode, n, constrained, len(sys.Subjects()), initial.HeapAlloc)
}
