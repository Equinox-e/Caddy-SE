package lexers

import (
	_ "embed"
	"encoding/json"
	chroma "github.com/alecthomas/chroma/v2"
)

// metadataJSON is generated from the unchanged embedded XML configurations.
//
//go:embed metadata_index.json
var metadataJSON string

type embeddedLexerMetadata struct {
	Path   string
	Config chroma.Config
}

var embeddedLexerIndex = func() []embeddedLexerMetadata {
	var entries []embeddedLexerMetadata
	if err := json.Unmarshal([]byte(metadataJSON), &entries); err != nil {
		panic(err)
	}
	return entries
}()
