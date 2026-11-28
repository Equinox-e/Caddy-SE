package chroma

import (
	"encoding/xml"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
)

func TestLazyStyleConcurrentCopyAndBuilder(t *testing.T) {
	var calls atomic.Int32
	original := MustNewStyle("lazy-test", StyleEntries{Background: "bg:#ffffff", Name: "bold #ff0000"})
	lazy := NewLazyStyle("lazy-test", func() (*Style, error) { calls.Add(1); return original, nil })
	copy := *lazy
	derived, err := copy.Builder().Add(Comment, "#00ff00").Build()
	if err != nil {
		t.Fatal(err)
	}
	if calls.Load() != 0 || lazy.Name != "lazy-test" {
		t.Fatal("eager initialization")
	}
	var wg sync.WaitGroup
	for i := 0; i < 32; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for j := 0; j < 20; j++ {
				if copy.Get(Name) != original.Get(Name) || lazy.Has(Name) != original.Has(Name) || derived.Get(Name) != original.Get(Name) {
					t.Error("entries differ")
				}
				if len(lazy.Types()) != len(original.Types()) {
					t.Error("types differ")
				}
				a, err := xml.Marshal(lazy)
				if err != nil {
					t.Error(err)
				}
				b, err := xml.Marshal(original)
				if err != nil || string(a) != string(b) {
					t.Error("XML differs")
				}
			}
		}()
	}
	wg.Wait()
	if calls.Load() != 1 {
		t.Fatalf("loader calls: %d", calls.Load())
	}
	copy.Name = "renamed"
	a, err := xml.Marshal(&copy)
	if err != nil || string(a) == "" {
		t.Fatal("renamed copy")
	}
	var decoded Style
	if err = xml.Unmarshal(a, &decoded); err != nil || decoded.Name != "renamed" {
		t.Fatal("copy name not preserved")
	}
}

func TestLazyStyleReplaysFailure(t *testing.T) {
	var calls atomic.Int32
	failure := errors.New("fixture failure")
	s := NewLazyStyle("failed", func() (*Style, error) { calls.Add(1); return nil, failure })
	for i := 0; i < 3; i++ {
		func() {
			defer func() {
				if recover() != failure {
					t.Error("panic not replayed")
				}
			}()
			s.Get(Text)
			t.Error("missing panic")
		}()
	}
	if calls.Load() != 1 {
		t.Fatal("failed loader reran")
	}
}

func TestLazyStyleUnmarshalReplacesDeferredState(t *testing.T) {
	s := NewLazyStyle("old", func() (*Style, error) { t.Fatal("stale loader used"); return nil, nil })
	if err := xml.Unmarshal([]byte(`<style name="new"><entry type="Text" style="#123456"/></style>`), s); err != nil {
		t.Fatal(err)
	}
	if s.Name != "new" || s.Get(Text).Colour.String() != "#123456" {
		t.Fatal("unmarshal did not replace lazy state")
	}
}
