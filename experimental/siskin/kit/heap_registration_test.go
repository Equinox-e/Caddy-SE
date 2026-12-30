//go:build linux && amd64

package trusted_test

import (
	"crypto/x509"
	"encoding/pem"
	"fmt"
	_ "golang.org/x/crypto/x509roots/fallback/bundle"
	"os"
	"sync"
	"sync/atomic"
	"testing"
)

// This test deliberately does not import the package that automatically
// registers the backup roots. Use one test per fresh process.
func TestSERegistration(t *testing.T) {
	blob, err := os.ReadFile(os.Getenv("SE_FIXTURE"))
	if err != nil {
		t.Fatal(err)
	}
	b, _ := pem.Decode(blob)
	if b == nil {
		t.Fatal("missing fixture")
	}
	fixture, err := x509.ParseCertificate(b.Bytes)
	if err != nil {
		t.Fatal(err)
	}
	system := x509.NewCertPool()
	system.AddCert(fixture)
	backup := x509.NewCertPool()
	mode := os.Getenv("SE_TEST_MODE")
	loaded := mode == "before" || mode == "force-before" || mode == "empty-before"
	force := mode == "force" || mode == "force-before" || mode == "force-then-clear"
	missing := mode == "empty" || mode == "empty-before"
	if loaded {
		orig, err := x509.SystemCertPool()
		if err != nil || orig.Equal(system) == missing {
			t.Fatal("preload mismatch")
		}
	}
	var count atomic.Int32
	x509.SESetEmbeddedRoots(func() *x509.CertPool {
		count.Add(1)
		return backup
	})
	if !loaded && count.Load() != 0 {
		t.Fatal("builder ran eagerly")
	}
	if mode == "force-then-clear" {
		if err := os.Setenv("GODEBUG", "x509usefallbackroots=0"); err != nil {
			t.Fatal(err)
		}
	}
	if mode == "file-then-force" {
		if err := os.Setenv("GODEBUG", "x509usefallbackroots=1"); err != nil {
			t.Fatal(err)
		}
	}
	want := system
	var calls int32
	if force || missing {
		want = backup
		calls = 1
	}
	var wg sync.WaitGroup
	start := make(chan struct{})
	for i := 0; i < 32; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-start
			got, err := x509.SystemCertPool()
			if err != nil || !got.Equal(want) {
				t.Error("unexpected pool")
			}
		}()
	}
	close(start)
	wg.Wait()
	if count.Load() != calls {
		t.Fatalf("builder calls=%d want %d", count.Load(), calls)
	}
	func() {
		defer func() {
			if recover() == nil {
				t.Error("allowed duplicate registration")
			}
		}()
		x509.SetFallbackRoots(system)
	}()
	fmt.Println("REGISTER", mode, count.Load())
}
