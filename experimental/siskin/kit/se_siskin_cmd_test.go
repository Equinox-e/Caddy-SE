package caddycmd

import (
	"github.com/spf13/cobra"
	"github.com/spf13/pflag"
	"os"
	"reflect"
	"testing"
)

func TestSECommandRouting(t *testing.T) {
	t.Setenv("CADDY_SE_EXPERIMENT_BOOT_RUN", "1")
	checkRun := func() *cobra.Command {
		root := seCommandLine([]string{"x", "run", "--config", "/tmp/service.json"})
		if len(root.Commands()) != 3 {
			t.Fatalf("short tree has %d commands, registrations %d, options %d", len(root.Commands()), len(seUnneededForRun), len(defaultFactory.options))
		}
		for _, name := range []string{"run", "manpage", "completion"} {
			cmd, rest, err := root.Find([]string{name})
			if err != nil || len(rest) != 0 || cmd.Name() != name || cmd.RunE == nil || Commands()[name].Name != name {
				t.Fatalf("missing builtin %s", name)
			}
		}
		return root
	}
	cold := checkRun()
	names := make(map[string]bool)
	for name := range Commands() {
		names[name] = true
	}
	original := defaultFactory.Build()
	for _, root := range []*cobra.Command{cold, checkRun()} {
		if root.VersionTemplate() != original.VersionTemplate() || root.HelpTemplate() != original.HelpTemplate() || root.Version != original.Version {
			t.Fatal("changed root settings")
		}
	}
	if len(names) != len(Commands()) {
		t.Fatal("missing registry entries")
	}
	for name := range Commands() {
		if !names[name] {
			t.Fatalf("missing registration %s", name)
		}
	}
	standard := len(original.Commands())
	if standard < 3 {
		t.Fatal(standard)
	}
	for _, args := range [][]string{nil, {"x"}, {"x", "run"}, {"x", "help", "run"}, {"x", "run", "-c", "/tmp/x.json"}, {"x", "version"}, {"x", "run", "--config", "relative.json"}, {"x", "run", "--config", "--help"}, {"x", "run", "--config", "/tmp/Caddyfile"}, {"x", "run", "--config", "-"}, {"x", "run", "--config", "/tmp/x.json", "--watch"}, {"x", "run", "--help", "/tmp/x.json"}, {"x", "reload", "--config", "/tmp/x.json"}, {"x", "start", "--config", "/tmp/x.json"}, {"x", "validate", "--config", "/tmp/x.json"}, {"x", "run", "--config", "/tmp/path.json.gz"}} {
		if seServiceInvocation(args) || len(seCommandLine(args).Commands()) != standard {
			t.Fatalf("incorrect shortcut %v", args)
		}
	}
	args := []string{"x", "run", "--config", "/tmp/dir with space/normal.json"}
	if err := os.Unsetenv("CADDY_SE_EXPERIMENT_BOOT_RUN"); err != nil {
		t.Fatal(err)
	}
	if !seServiceInvocation(args) || len(seCommandLine(args).Commands()) != 3 {
		t.Fatal("expected foreground service")
	}
	for _, a := range [][]string{{"x", "reload", "--config", "/tmp/service.json"}, {"x", "run", "--config", "/tmp/service.json", "--watch"}, {"x", "run", "--config", "relative.json"}, {"x", "run", "--help"}, {"x", "list-modules"}} {
		if len(seCommandLine(a).Commands()) != standard {
			t.Fatalf("unexpected default shortcut for %v", a)
		}
	}
	func() {
		saved := defaultFactory.options
		defer func() { defaultFactory.options = saved }()
		called := false
		defaultFactory.Use(func(root *cobra.Command) { called = true })
		if len(seCommandLine(args).Commands()) != standard || !called {
			t.Fatal("additional root options must always execute")
		}
	}()
	t.Setenv("CADDY_SE_EXPERIMENT_BOOT_RUN", "")
	if len(seCommandLine(args).Commands()) != standard {
		t.Fatal("explicitly empty")
	}
	t.Setenv("CADDY_SE_EXPERIMENT_BOOT_RUN", "0")
	if len(seCommandLine(args).Commands()) != standard {
		t.Fatal("explicit full tree")
	}
	t.Setenv("CADDY_SE_EXPERIMENT_BOOT_RUN", "yes")
	if len(seCommandLine(args).Commands()) != standard {
		t.Fatal("unknown mode")
	}
}

func TestSECommandArguments(t *testing.T) {
	for _, path := range []string{"/tmp/lab.json", "/tmp/space dir/--help.json", "/tmp/тест.json"} {
		args := []string{"caddy", "run", "--config", path}
		t.Setenv("CADDY_SE_EXPERIMENT_BOOT_RUN", "1")
		trees := []*cobra.Command{defaultFactory.Build(), seCommandLine(args)}
		if err := os.Unsetenv("CADDY_SE_EXPERIMENT_BOOT_RUN"); err != nil {
			t.Fatal(err)
		}
		trees = append(trees, seCommandLine(args))
		signatures := []map[string][4]string{}
		for _, root := range trees {
			cmd, other, err := root.Find(args[1:])
			if err != nil || cmd.Name() != "run" || cmd.RunE == nil {
				t.Fatal(err)
			}
			sig := map[string][4]string{}
			// Intercept only the final call. Exercise Cobra's normal parsing.
			called := false
			cmd.RunE = func(c *cobra.Command, x []string) error {
				if called || len(x) != 0 {
					t.Fatal("arguments", x)
				}
				called = true
				c.Flags().VisitAll(func(f *pflag.Flag) {
					sig[f.Name] = [4]string{f.Shorthand, f.Value.String(), f.DefValue, f.Value.Type()}
				})
				return nil
			}
			if !reflect.DeepEqual(other, args[2:]) {
				t.Fatal(other)
			}
			root.SetArgs(args[1:])
			if err := root.Execute(); err != nil || !called || sig["config"][1] != path {
				t.Fatal(err, sig["config"])
			}
			signatures = append(signatures, sig)
		}
		if !reflect.DeepEqual(signatures[0], signatures[1]) || !reflect.DeepEqual(signatures[0], signatures[2]) {
			t.Fatal("mismatched flags")
		}
	}
}

func TestSECommandStartupAllocs(t *testing.T) {
	args := []string{"x", "run", "--config", "/tmp/lab.json"}
	t.Setenv("CADDY_SE_EXPERIMENT_BOOT_RUN", "1")
	full := testing.AllocsPerRun(30, func() { _ = defaultFactory.Build() })
	compact := testing.AllocsPerRun(30, func() { _ = seCommandLine(args) })
	if compact >= full {
		t.Fatalf("allocations %.2f and %.2f", compact, full)
	}
	t.Logf("root allocations %.2f -> %.2f", full, compact)
}
