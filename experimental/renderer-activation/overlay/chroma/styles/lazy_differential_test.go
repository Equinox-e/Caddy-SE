package styles

import (
	"encoding/xml"
	"github.com/alecthomas/chroma/v2"
	"testing"
)

var initialEmbeddedRegistryCount = len(Registry)

func TestAllLazyStylesMatchOriginalXML(t *testing.T) {
	if initialEmbeddedRegistryCount != len(embeddedStyleIndex) {
		t.Fatal("initial registry count differs")
	}
	for _, item := range embeddedStyleIndex {
		t.Run(item.name, func(t *testing.T) {
			f, err := embedded.Open(item.filename)
			if err != nil {
				t.Fatal(err)
			}
			defer f.Close()
			original, err := chroma.NewXMLStyle(f)
			if err != nil {
				t.Fatal(err)
			}
			lazy := Get(item.name)
			if lazy.Name != original.Name {
				t.Fatal("name differs")
			}
			a, err := xml.Marshal(original)
			if err != nil {
				t.Fatal(err)
			}
			b, err := xml.Marshal(lazy)
			if err != nil || string(a) != string(b) {
				t.Fatal("full canonical XML differs")
			}
			types := append(original.Types(), chroma.LineHighlight, chroma.LineNumbers, chroma.LineNumbersTable, chroma.Text, chroma.NameVariable)
			for _, tt := range types {
				if lazy.Get(tt) != original.Get(tt) || lazy.Has(tt) != original.Has(tt) {
					t.Fatalf("entry differs: %v", tt)
				}
			}
			derived, err := lazy.Builder().Add(chroma.Comment, "#012345").Build()
			if err != nil {
				t.Fatal(err)
			}
			expected, err := original.Builder().Add(chroma.Comment, "#012345").Build()
			if err != nil {
				t.Fatal(err)
			}
			for _, tt := range types {
				if derived.Get(tt) != expected.Get(tt) {
					t.Fatalf("inherited entry differs: %v", tt)
				}
			}
		})
	}
}
