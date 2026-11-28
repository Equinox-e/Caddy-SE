package templates

import (
	"github.com/alecthomas/chroma/v2/lexers"
	"github.com/alecthomas/chroma/v2/styles"
	"sync"
)

var markdownActivation sync.Once

// PrepareMarkdown initializes rendering dependencies before activating template-capable routes.
func PrepareMarkdown() {
	markdownActivation.Do(func() { lexers.GlobalLexerRegistry.Initialize(); styles.Initialize() })
}
