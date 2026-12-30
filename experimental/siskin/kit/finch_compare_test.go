package reflect_test

import (
	"reflect"
	"testing"
)

func TestSEFinchIndex(t *testing.T) {
	type report struct {
		n, bytes int
		err      string
	}
	const workers = 16
	out := make(chan report, workers)
	for i := 0; i < workers; i++ {
		go func(n int) {
			size, bytes, err := reflect.SEIndexAudit(n, workers)
			out <- report{size, bytes, err}
		}(i)
	}
	count, bytes := 0, 0
	for i := 0; i < workers; i++ {
		z := <-out
		if z.err != "" {
			t.Fatal(z.err)
		}
		if z.bytes < 4 || (i > 0 && z.bytes != bytes) {
			t.Fatal("unstable sparse table")
		}
		count += z.n
		bytes = z.bytes
	}
	t.Log("verified", count, "compiled types and missing names in 16 workers with", bytes, "index bytes")
	if count < 128 || bytes != ((count+7)/8)*4 {
		t.Fatal("dense index")
	}
}
