package styles

import (
	"embed"
	"sort"
	"strings"
	"sync"

	"github.com/alecthomas/chroma/v2"
)

//go:embed *.xml
var embedded embed.FS

// Registry of Styles.
var Registry = func() map[string]*chroma.Style {
	registry := map[string]*chroma.Style{}
	for _, item := range embeddedStyleIndex {
		filename, name := item.filename, item.name
		registry[strings.ToLower(name)] = chroma.NewLazyStyle(name, func() (*chroma.Style, error) {
			r, err := embedded.Open(filename)
			if err != nil {
				return nil, err
			}
			defer r.Close()
			return chroma.NewXMLStyle(r)
		})
	}
	return registry
}()

// Fallback style. Reassign to change the default fallback style.
var Fallback = Registry["swapoff"]

// Register a chroma.Style.
func Register(style *chroma.Style) *chroma.Style {
	Registry[strings.ToLower(style.Name)] = style
	return style
}

// Names of all available styles.
func Names() []string {
	out := []string{}
	for name := range Registry {
		out = append(out, name)
	}
	sort.Strings(out)
	return out
}

// Get named style, or Fallback.
func Get(name string) *chroma.Style {
	if style, ok := Registry[strings.ToLower(name)]; ok {
		return style
	}
	return Fallback
}

var initializeOnce sync.Once

// Initialize resolves all registered embedded styles before Caddy exposes templates.
func Initialize() {
	initializeOnce.Do(func() {
		for _, style := range Registry {
			style.Types()
		}
	})
}
