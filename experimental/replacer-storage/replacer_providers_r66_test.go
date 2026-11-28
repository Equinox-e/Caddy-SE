package caddy

import (
	"fmt"
	"sync"
	"testing"
)

func TestReplacerR66OwnerAndPrecedence(t *testing.T) {
	for _, empty := range []bool{false, true} {
		t.Run(fmt.Sprint(empty), func(t *testing.T) {
			r := NewReplacer()
			if empty {
				r = NewEmptyReplacer()
			}
			view := r.WithoutFile()
			r.ReserveStatic(64)
			r.Set("r66.key", "original")
			view.Map(func(key string) (any, bool) { return "later", key == "r66.key" })
			if got := view.ReplaceAll("{r66.key}", ""); got != "original" {
				t.Fatal(got)
			}
			view.Set("r66.key", "changed")
			if got, _ := r.Get("r66.key"); got != "changed" {
				t.Fatal(got)
			}
			view.Delete("r66.key")
			if got := view.ReplaceAll("{r66.key}", ""); got != "later" {
				t.Fatal(got)
			}
			r.Map(func(key string) (any, bool) { return "root", key == "r66.root" })
			if got, ok := view.Get("r66.root"); ok || got != nil {
				t.Fatal(got, ok)
			}
		})
	}
}

func TestReplacerR66SharedConcurrentStore(t *testing.T) {
	r := NewReplacer()
	view := r.WithoutFile()
	var wg sync.WaitGroup
	for worker := 0; worker < 8; worker++ {
		wg.Add(1)
		go func(worker int) {
			defer wg.Done()
			key := fmt.Sprintf("r66.worker.%d", worker)
			for i := 0; i < 100; i++ {
				view.Set(key, i)
				if got, ok := r.Get(key); !ok || got != i {
					t.Errorf("%v %v", got, ok)
				}
				view.Delete(key)
			}
		}(worker)
	}
	wg.Wait()
}

func BenchmarkReplacerR66HTTPProvider(b *testing.B) {
	provider := func(key string) (any, bool) { return "value", key == "r66.http" }
	b.ReportAllocs()
	for i := 0; i < b.N; i++ {
		r := NewReplacer()
		r.Map(provider)
		if got, _ := r.Get("r66.http"); got != "value" {
			b.Fatal(got)
		}
	}
}
