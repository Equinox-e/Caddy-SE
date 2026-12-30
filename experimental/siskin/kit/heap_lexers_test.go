//go:build linux && amd64

package lexers_test

import (
	"crypto/sha256"
	"fmt"
	"os"
	"runtime"
	"runtime/debug"
	"sync"
	"testing"

	"github.com/alecthomas/chroma/v2"
	"github.com/alecthomas/chroma/v2/lexers"
)

func TestSEStaticTables(t *testing.T) {
	debug.FreeOSMemory()
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	lexers.LoadEmbeddedSE()
	if lexers.Get("lisp") != lexers.CommonLisp || lexers.Get("elisp") != lexers.EmacsLisp {
		t.Fatal("lexer overrides missing")
	}
	const input = "(defun hello (name) (let ((val (cons 1 2))) (message \"name: %s\" name) (cdr (list 1 val))))\n(lambda (x) (if (car x) (concat \"hello\" (format \"%s\" x)) nil))\n"
	type answer struct {
		text   string
		tokens int
	}
	var out [16]answer
	start := make(chan struct{})
	var done sync.WaitGroup
	for i := range out {
		done.Add(1)
		go func() {
			defer done.Done()
			<-start
			h := sha256.New()
			for _, lexer := range []chroma.Lexer{lexers.CommonLisp, lexers.EmacsLisp} {
				it, err := lexer.Tokenise(nil, input)
				if err != nil {
					t.Error(err)
					return
				}
				raw := ""
				for v := it(); v != chroma.EOF; v = it() {
					raw += v.Value
					fmt.Fprintf(h, "%d/%q\n", v.Type, v.Value)
					out[i].tokens++
				}
				if raw != input {
					t.Error("text lost")
					return
				}
			}
			out[i].text = fmt.Sprintf("%x", h.Sum(nil))
		}()
	}
	close(start)
	done.Wait()
	for _, r := range out {
		if r != out[0] || r.tokens < 60 {
			t.Fatal("concurrent lexer output differs")
		}
	}
	if want := os.Getenv("SE_LEXER_REFERENCE"); want != "" && out[0].text != want {
		t.Fatal("output differs from reference")
	}
	fmt.Println("LEXERS", out[0].text, out[0].tokens, len(out), m.HeapAlloc)
}
