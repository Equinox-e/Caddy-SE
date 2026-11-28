package lexers

import (
	"encoding/json"
	chroma "github.com/alecthomas/chroma/v2"
	"io/fs"
	"reflect"
	"sync"
	"testing"
)

func TestGeneratedMetadataMatchesEveryOriginalXML(t *testing.T) {
	paths, err := fs.Glob(embedded, "embedded/*.xml")
	if err != nil {
		t.Fatal(err)
	}
	if len(paths) != len(embeddedLexerIndex) {
		t.Fatal("metadata count differs")
	}
	original, indexed := chroma.NewLexerRegistry(), chroma.NewLexerRegistry()
	for i, item := range embeddedLexerIndex {
		if item.Path != paths[i] {
			t.Fatal("registry input order differs")
		}
		old, err := chroma.NewXMLLexer(embedded, item.Path)
		if err != nil {
			t.Fatal(err)
		}
		fresh, err := chroma.NewXMLLexerWithConfig(embedded, item.Path, &item.Config)
		if err != nil {
			t.Fatal(err)
		}
		t.Run(item.Path, func(t *testing.T) {
			if !reflect.DeepEqual(old.Config(), fresh.Config()) {
				t.Fatalf("metadata differs: %#v != %#v", old.Config(), fresh.Config())
			}
		})
		original.Register(old)
		indexed.Register(fresh)
	}
	if !reflect.DeepEqual(original.Names(true), indexed.Names(true)) || !reflect.DeepEqual(original.Aliases(false), indexed.Aliases(false)) {
		t.Fatal("names/aliases differ")
	}
	for _, item := range embeddedLexerIndex {
		for _, name := range append([]string{item.Config.Name}, item.Config.Aliases...) {
			if !reflect.DeepEqual(original.Get(name).Config(), indexed.Get(name).Config()) {
				t.Fatalf("lookup differs: %s", name)
			}
		}
		for _, mime := range item.Config.MimeTypes {
			a, b := original.MatchMimeType(mime), indexed.MatchMimeType(mime)
			if !reflect.DeepEqual(a.Config(), b.Config()) {
				t.Fatalf("MIME match differs: %s", mime)
			}
		}
	}
}

func TestIndexedLexersConcurrentTokenization(t *testing.T) {
	samples := map[string]string{"TOML": "title = \"example\"\n", "JSON": "{\"a\":1}", "Bash": "echo hello\n"}
	var wg sync.WaitGroup
	for name, text := range samples {
		var config *chroma.Config
		var path string
		for _, item := range embeddedLexerIndex {
			if item.Config.Name == name {
				copy := item.Config
				config = &copy
				path = item.Path
				break
			}
		}
		if config == nil {
			t.Fatalf("missing %s", name)
		}
		old, err := chroma.NewXMLLexer(embedded, path)
		if err != nil {
			t.Fatal(err)
		}
		old.SetRegistry(GlobalLexerRegistry)
		a, err := old.Tokenise(nil, text)
		if err != nil {
			t.Fatal(err)
		}
		expected := a.Tokens()
		fresh, err := chroma.NewXMLLexerWithConfig(embedded, path, config)
		if err != nil {
			t.Fatal(err)
		}
		fresh.SetRegistry(GlobalLexerRegistry)
		for i := 0; i < 16; i++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				tokens, err := fresh.Tokenise(nil, text)
				if err != nil {
					t.Error(err)
					return
				}
				if !reflect.DeepEqual(tokens.Tokens(), expected) {
					t.Error("token stream differs")
				}
			}()
		}
	}
	wg.Wait()
}

func BenchmarkMetadataXML(b *testing.B) {
	for i := 0; i < b.N; i++ {
		for _, item := range embeddedLexerIndex {
			if _, err := chroma.NewXMLLexer(embedded, item.Path); err != nil {
				b.Fatal(err)
			}
		}
	}
}
func BenchmarkMetadataIndexed(b *testing.B) {
	for i := 0; i < b.N; i++ {
		for _, item := range embeddedLexerIndex {
			config := item.Config
			if _, err := chroma.NewXMLLexerWithConfig(embedded, item.Path, &config); err != nil {
				b.Fatal(err)
			}
		}
	}
}

func BenchmarkMetadataJSONDecode(b *testing.B) {
	for i := 0; i < b.N; i++ {
		var entries []embeddedLexerMetadata
		if err := json.Unmarshal([]byte(metadataJSON), &entries); err != nil || len(entries) != len(embeddedLexerIndex) {
			b.Fatal("JSON index decode failed", err)
		}
	}
}
