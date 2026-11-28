package main

import (
	"encoding/json"
	"fmt"
	chroma "github.com/alecthomas/chroma/v2"
	"os"
	"path/filepath"
)

func main() {
	if len(os.Args) != 2 {
		panic("expected original Chroma module directory")
	}
	paths, err := filepath.Glob(filepath.Join(os.Args[1], "lexers/embedded/*.xml"))
	if err != nil || len(paths) == 0 {
		panic("missing XML assets")
	}
	type entry struct {
		Path   string
		Config chroma.Config
	}
	entries := []entry{}
	for _, path := range paths {
		lexer, err := chroma.NewXMLLexer(os.DirFS(os.Args[1]), "lexers/embedded/"+filepath.Base(path))
		if err != nil {
			panic(err)
		}
		entries = append(entries, entry{"embedded/" + filepath.Base(path), *lexer.Config()})
	}
	encoder := json.NewEncoder(os.Stdout)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(entries); err != nil {
		panic(err)
	}
	fmt.Fprintf(os.Stderr, "indexed %d XML lexer configs\n", len(entries))
}
