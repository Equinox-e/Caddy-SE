package runtime_test

import (
	"runtime"
	"testing"
)

func TestTypeIndexR79(t *testing.T) {
	count, index, ok := runtime.TypeIndexR79MatchesWalk()
	if !ok {
		t.Fatalf("index mismatch at %d", count)
	}
	t.Logf("descriptors=%d index_present=%v", count, index)
}
