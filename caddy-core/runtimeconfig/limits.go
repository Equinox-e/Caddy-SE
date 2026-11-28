package runtimeconfig

import (
	"log/slog"
	"os"
	"runtime"

	"github.com/KimMachineGun/automemlimit/memlimit"
	"go.uber.org/automaxprocs/maxprocs"
	"go.uber.org/zap"
	"go.uber.org/zap/exp/zapslog"
)

// ConfigureLimits applies the Go CPU and memory defaults used by Caddy run.
// The returned function restores the previous CPU setting.
func ConfigureLimits(logger *zap.Logger) func() {
	previous := runtime.GOMAXPROCS(0)
	undo, err := maxprocs.Set(maxprocs.Logger(logger.Sugar().Infof))
	if err != nil {
		logger.Warn("failed to set GOMAXPROCS", zap.Error(err))
	}
	if _, explicit := os.LookupEnv("GOMAXPROCS"); !explicit {
		// A parent's CPU quota can be larger than this process's startup
		// affinity. Starting more Go processors cannot use those CPUs.
		if available := runtime.NumCPU(); runtime.GOMAXPROCS(0) > available {
			runtime.GOMAXPROCS(available)
			logger.Info("limited GOMAXPROCS to CPUs available at startup", zap.Int("GOMAXPROCS", available))
			undo = func() { runtime.GOMAXPROCS(previous) }
		}
	}

	_, _ = memlimit.SetGoMemLimitWithOpts(
		memlimit.WithLogger(
			slog.New(zapslog.NewHandler(
				logger.Core(),
				zapslog.WithName("memlimit"),
				zapslog.AddStacktraceAt(slog.Level(127)),
			)),
		),
		memlimit.WithProvider(
			memlimit.ApplyFallback(memlimit.FromCgroup, memlimit.FromSystem),
		),
	)
	return undo
}
