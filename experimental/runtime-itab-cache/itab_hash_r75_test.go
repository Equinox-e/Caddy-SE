package runtime_test

import (
	"runtime"
	"testing"
)

func TestITabHashFixtureR75(t *testing.T) {
	if !runtime.ITabHashFixtureR75() {
		t.Fatal("static/dynamic/zero hash or collision/duplicate lookup changed")
	}
}

func TestITabStaticHashesR75(t *testing.T) {
	count, ok := runtime.ITabStaticHashesR75()
	if !ok {
		t.Fatalf("static hash invariant failed after %d itabs", count)
	}
	t.Logf("verified %d static compiler hashes", count)
}
