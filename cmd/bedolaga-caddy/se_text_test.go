//go:build se_xhttp

package main

import (
	"bytes"
	"crypto/sha256"
	"fmt"
	"sync"
	"testing"

	"github.com/Masterminds/semver/v3"
	"github.com/russross/blackfriday/v2"
	"github.com/smallstep/cli-utils/usage"
	"github.com/yuin/goldmark"
	"github.com/yuin/goldmark/extension"
	"github.com/yuin/goldmark/util"
)

// TestSETextFirstUse runs in a fresh test process before the other SE tests.
// The digest covers output from the unmodified versions in the module cache.
func TestSETextFirstUse(t *testing.T) {
	const input = "# HELLO Straße\n\n- [x] ok\n\n[link](https://example.test/) &amp; &copy;\n\n" +
		"www.example.org http://example.org me@example.org\n\n" +
		"| hello | world |\n| :--- | ---: |\n| ABC | 123 |\n\n<em title=\"x\">html</em>\n\n<!-- end -->\n"
	const address = "me@example.org"
	const expected = "9ebf3b18f0e4871bc3571619b8124d5c43309e28975f1b5c4d895d33ddd2e15f"
	var wg sync.WaitGroup
	start := make(chan struct{})
	for range 16 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-start
			var out bytes.Buffer
			md := goldmark.New(goldmark.WithExtensions(extension.GFM))
			if err := md.Convert([]byte(input), &out); err != nil {
				t.Error(err)
				return
			}
			out.Write(blackfriday.Run([]byte(input)))
			out.Write(usage.Render([]byte("## Usage\n\nPrint **value**\n")))
			if got := fmt.Sprintf("%x", sha256.Sum256(out.Bytes())); got != expected {
				t.Errorf("unexpected text output %s", got)
			}
			if folded := util.DoFullUnicodeCaseFolding([]byte("Straße")); string(folded) != "strasse" {
				t.Errorf("case folding %q", folded)
			}
			if util.FindEmailIndex([]byte(address+" ")) != len(address) {
				t.Error("wrong email boundary")
			}
			v, err := semver.NewVersion("v1.4.2")
			if err != nil {
				t.Error(err)
				return
			}
			c, err := semver.NewConstraint("1.2 - 1.6 || >= 2.0.0")
			if err != nil || !c.Check(v) {
				t.Errorf("valid range rejected %v", err)
			}
			if _, err := semver.NewConstraint("not-a-range"); err == nil {
				t.Error("invalid range accepted")
			}
		}()
	}
	close(start)
	wg.Wait()
}
