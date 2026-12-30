package html

import (
	"strings"
	"sync"
	"testing"
)

// The upstream package's entity tests enumerate both package maps.
var entity, entity2 = seEntityMaps()

func TestSEEntityRoundTrip(t *testing.T) {
	if len(entity) < 2000 || len(entity2) < 80 {
		t.Fatal(len(entity), len(entity2))
	}
	for k, v := range entity {
		if got := UnescapeString("&" + k); got != string(v) {
			t.Fatalf("%q -> %q", k, got)
		}
	}
	for k, v := range entity2 {
		if got := UnescapeString("&" + k); got != string(v[:]) {
			t.Fatalf("%q -> %q", k, got)
		}
	}
}
func TestSEConcurrentEscape(t *testing.T) {
	var wg sync.WaitGroup
	for i := 0; i < 32; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for n := 0; n < 200; n++ {
				a := UnescapeString("&#128525; &#127867; &amp;&lt; &unknown;")
				if !strings.HasPrefix(a, "😍 🍻 &< &unknown;") {
					t.Errorf("%q", a)
					return
				}
			}
		}()
	}
	wg.Wait()
}
