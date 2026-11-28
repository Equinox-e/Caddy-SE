package caddy

import (
	"fmt"
	"sync"
	"testing"
)

func TestReplacerStaticCapacityPreservesProvidersAndSharedViews(t *testing.T) {
	r := NewEmptyReplacer()
	view := r.WithoutFile().WithoutFile()
	r.Map(func(key string) (any, bool) { return "fallback", key == "name" })
	view.ReserveStatic(24)
	view.Set("name", "static")
	r.Set("prefix.one", nil)
	r.ReserveStatic(64) // a populated map must keep every existing value
	for _, rep := range []*Replacer{r, view} {
		if val, ok := rep.Get("name"); !ok || val != "static" {
			t.Fatalf("name=%v/%v", val, ok)
		}
		if val, ok := rep.Get("prefix.one"); !ok || val != nil {
			t.Fatalf("nil=%v/%v", val, ok)
		}
	}
	view.DeleteByPrefix("prefix.")
	if _, ok := r.Get("prefix.one"); ok {
		t.Fatal("shared prefix deletion lost")
	}
	view.Delete("name")
	if val, ok := r.Get("name"); !ok || val != "fallback" {
		t.Fatalf("fallback=%v/%v", val, ok)
	}
}

func TestReplacerStaticCapacityConcurrentAccess(t *testing.T) {
	r := NewReplacer()
	view := r.WithoutFile()
	var wg sync.WaitGroup
	for worker := range 8 {
		wg.Go(func() {
			for i := range 100 {
				key := fmt.Sprintf("item.%d.%d", worker, i)
				view.ReserveStatic(24)
				view.Set(key, i)
				if got, ok := r.Get(key); !ok || got != i {
					t.Errorf("lost %s=%v", key, got)
				}
				view.Delete(key)
				_ = r.WithoutFile()
			}
		})
	}
	wg.Wait()
}

func BenchmarkReplacerProxyBatch(b *testing.B) {
	var keys [20]string
	for i := range keys {
		keys[i] = fmt.Sprintf("http.reverse_proxy.value.%d", i)
	}
	for _, reserve := range []bool{false, true} {
		b.Run(fmt.Sprintf("reserve=%v", reserve), func(b *testing.B) {
			b.ReportAllocs()
			for range b.N {
				r := NewReplacer()
				if reserve {
					r.ReserveStatic(24)
				}
				for _, key := range keys {
					r.Set(key, "value")
				}
				if got, ok := r.Get(keys[19]); !ok || got != "value" {
					b.Fatal(got)
				}
			}
		})
	}
}
