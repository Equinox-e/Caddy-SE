//go:build linux

package vpnruntime

// runtimeExtension is an optional, build-selected research data path. The
// normal build never installs a planner and retains the complete Go runtime.
type runtimeExtension interface {
	PlanReload([]byte) ([]byte, func() error, error)
	Start() error
	Close()
	Done() <-chan error
}

var prepareRuntimeExtension func([]byte, string) ([]byte, runtimeExtension, error)

var execRuntimeController func(residual, submitted []byte, dir, xrayConfig, xray, supervisor string) error
