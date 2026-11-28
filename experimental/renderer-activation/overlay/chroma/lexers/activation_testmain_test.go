package lexers_test

import (
	"github.com/alecthomas/chroma/v2/lexers"
	"os"
	"testing"
)

// Existing upstream tests directly iterate Lexers; force explicit population so
// every original regex/golden case still executes rather than an empty subset.
func TestMain(m *testing.M) {
	lexers.GlobalLexerRegistry.Initialize()
	if len(lexers.GlobalLexerRegistry.Lexers) < 275 {
		panic("incomplete lexer corpus")
	}
	os.Exit(m.Run())
}
