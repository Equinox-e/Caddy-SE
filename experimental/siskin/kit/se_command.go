package caddycmd

import (
	"github.com/spf13/cobra"
	"os"
	"path/filepath"
	"strings"
)

// Only optimize assembly of the command tree for the narrow, unambiguous
// foreground service invocation. All configuration handling stays in cmdRun.
// Full CLI, registered commands and the public factory remain available.
func seServiceInvocation(argv []string) bool {
	return len(argv) == 4 && argv[1] == "run" && argv[2] == "--config" &&
		filepath.IsAbs(argv[3]) && strings.HasSuffix(argv[3], ".json")
}

func seCommandLine(argv []string) *cobra.Command {
	if os.Getenv("CADDY_SE_EXPERIMENT_BOOT_RUN") == "1" && seServiceInvocation(argv) {
		commandsMu.RLock()
		run, ok := commands["run"]
		commandsMu.RUnlock()
		if ok && run.Name == "run" && run.CobraFunc != nil {
			root := defaultFactory.constructor()
			root.SetVersionTemplate("{{.Version}}\n")
			root.SetHelpTemplate(root.HelpTemplate() + "\n" + fullDocsFooter + "\n")
			root.AddCommand(caddyCmdToCobra(run))
			return root
		}
	}
	return defaultFactory.Build()
}
