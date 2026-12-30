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

// RegisterCommand holds commandsMu while appending each option. Track
// indices, not len(commands): building Caddy's root adds two names to
// that map. Preserve every non-command hook and their original order.
var seUnneededForRun []int
var seHasRun bool

func seRegisterOption(name string, setup func(*cobra.Command)) {
	if name == "run" {
		seHasRun = true
	} else {
		seUnneededForRun = append(seUnneededForRun, len(defaultFactory.options))
	}
	defaultFactory.Use(setup)
}

func seRunFactory() (rootCommandFactory, bool) {
	commandsMu.RLock()
	defer commandsMu.RUnlock()
	// Pinned version: run, the root templates and the documentation
	// commands. Preserve the full tree if a custom option is present.
	const count = 3
	if !seHasRun || len(defaultFactory.options) != len(seUnneededForRun)+count {
		return rootCommandFactory{}, false
	}
	factory := *defaultFactory
	factory.options = make([]func(*cobra.Command), 0, count)
	omit := seUnneededForRun
	for i, setup := range defaultFactory.options {
		if len(omit) != 0 && i == omit[0] {
			omit = omit[1:]
			continue
		}
		factory.options = append(factory.options, setup)
	}
	return factory, len(omit) == 0 && len(factory.options) == count
}

func seCommandLine(argv []string) *cobra.Command {
	mode, set := os.LookupEnv("CADDY_SE_EXPERIMENT_BOOT_RUN")
	if (!set || mode == "1") && seServiceInvocation(argv) {
		if factory, ok := seRunFactory(); ok {
			// Build after releasing commandsMu. The documentation
			// callback updates the command registry under a write lock.
			return factory.Build()
		}
	}
	return defaultFactory.Build()
}
