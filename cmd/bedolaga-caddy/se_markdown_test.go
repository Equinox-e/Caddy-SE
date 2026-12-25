//go:build linux && cgo && se_xhttp

package main

import (
	"bytes"
	"crypto/sha256"
	"fmt"
	"sync"
	"testing"

	"github.com/caddyserver/caddy/v2/modules/caddyhttp/templates"
)

// Reference output from the unmodified Chroma registries. Exercise concurrent
// first use, embedded lexers, native overrides and the unknown-language fallback.
func TestSEMarkdown(t *testing.T) {
	const input = "## Test\n~~~go\npackage main\n~~~\n~~~python\nprint(42)\n~~~\n~~~mysql\nSELECT 1;\n~~~\n~~~dns\na IN A 127.0.0.1\n~~~\n~~~zed\ndefinition user {}\n~~~\n~~~html\n<div>test</div>\n~~~\n~~~unknown\ntext\n~~~\n~~~json\n{\"v\":123}\n~~~"
	const expected = "dd8c25ef6365657c5ae90e1d257addad0c63aaf32d1e1eb972cf837360be1b7c"
	var wg sync.WaitGroup
	start := make(chan struct{})
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			var ctx templates.TemplateContext
			var buf bytes.Buffer
			tpl, err := ctx.NewTemplate("test").Parse("{{markdown .}}")
			if err != nil {
				t.Error(err)
				return
			}
			<-start
			if err := tpl.Execute(&buf, input); err != nil {
				t.Error(err)
				return
			}
			if got := fmt.Sprintf("%x", sha256.Sum256(buf.Bytes())); got != expected {
				t.Errorf("unexpected highlighted output %s (%d bytes)", got, buf.Len())
			}
		}()
	}
	close(start)
	wg.Wait()
}
