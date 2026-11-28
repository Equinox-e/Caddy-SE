package main

import (
	"bytes"
	"fmt"
	chroma "github.com/alecthomas/chroma/v2"
	"go/format"
	"os"
	"path/filepath"
	"reflect"
	"strconv"
	"strings"
)

func list(values []string) string {
	if values == nil {
		return "nil"
	}
	out := []string{}
	for _, s := range values {
		out = append(out, strconv.Quote(s))
	}
	return "[]string{" + strings.Join(out, ",") + "}"
}
func number(v float32) string { return strconv.FormatFloat(float64(v), 'g', -1, 32) }
func main() {
	if len(os.Args) != 2 {
		panic("expected upstream module directory")
	}
	expected := []string{"Name", "Aliases", "Filenames", "AliasFilenames", "MimeTypes", "CaseInsensitive", "DotAll", "NotMultiline", "EnsureNL", "Priority", "Analyse"}
	typ := reflect.TypeOf(chroma.Config{})
	if typ.NumField() != len(expected) {
		panic("Config fields changed")
	}
	for i, n := range expected {
		if typ.Field(i).Name != n {
			panic("Config field order changed")
		}
	}
	paths, err := filepath.Glob(filepath.Join(os.Args[1], "lexers/embedded/*.xml"))
	if err != nil || len(paths) == 0 {
		panic("missing XML lexers")
	}
	var b bytes.Buffer
	fmt.Fprintln(&b, "// Code generated from unchanged Chroma 2.24.1 XML lexer metadata; DO NOT EDIT.\npackage lexers\nimport chroma \"github.com/alecthomas/chroma/v2\"\nvar embeddedLexerIndex = [...]struct {path string; config chroma.Config}{")
	for _, p := range paths {
		relative := "lexers/embedded/" + filepath.Base(p)
		lexer, err := chroma.NewXMLLexer(os.DirFS(os.Args[1]), relative)
		if err != nil {
			panic(err)
		}
		c := lexer.Config()
		analyse := "nil"
		if c.Analyse != nil {
			regexes := "nil"
			if c.Analyse.Regexes != nil {
				parts := []string{}
				for _, v := range c.Analyse.Regexes {
					parts = append(parts, "{Pattern:"+strconv.Quote(v.Pattern)+",Score:"+number(v.Score)+"}")
				}
				regexes = "[]chroma.RegexConfig{" + strings.Join(parts, ",") + "}"
			}
			analyse = fmt.Sprintf("&chroma.AnalyseConfig{Regexes:%s,First:%t}", regexes, c.Analyse.First)
		}
		fmt.Fprintf(&b, "{%q,chroma.Config{Name:%q,Aliases:%s,Filenames:%s,AliasFilenames:%s,MimeTypes:%s,CaseInsensitive:%t,DotAll:%t,NotMultiline:%t,EnsureNL:%t,Priority:%s,Analyse:%s}},\n", "embedded/"+filepath.Base(p), c.Name, list(c.Aliases), list(c.Filenames), list(c.AliasFilenames), list(c.MimeTypes), c.CaseInsensitive, c.DotAll, c.NotMultiline, c.EnsureNL, number(c.Priority), analyse)
	}
	fmt.Fprintln(&b, "}")
	data, err := format.Source(b.Bytes())
	if err != nil {
		panic(err)
	}
	if _, err = os.Stdout.Write(data); err != nil {
		panic(err)
	}
	fmt.Fprintf(os.Stderr, "indexed %d XML lexer configs\n", len(paths))
}
