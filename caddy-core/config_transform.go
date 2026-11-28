package caddy

import "fmt"

type registeredConfigTransform struct {
	apply       func([]byte) ([]byte, func() error, error)
	runtimeOnly bool
}

// configTransform is protected by rawCfgMu, including callback execution.
var configTransform *registeredConfigTransform

// RegisterConfigTransform installs a process-owned configuration transform before
// validation and app replacement, for Load and all configuration API mutations.
// Only one owner is allowed. The returned removal function is idempotent.
// The callback must not call configuration APIs or register another transform.
// Ordinary Caddy processes do not install a transform.
func RegisterConfigTransform(transform func([]byte) ([]byte, error)) (func(), error) {
	return registerConfigTransform(transform, false)
}

// RegisterRuntimeConfigTransform transforms the app configuration while keeping
// the submitted configuration as the source for admin reads, edits and autosave.
// It follows the ownership and callback rules of RegisterConfigTransform.
func RegisterRuntimeConfigTransform(transform func([]byte) ([]byte, error)) (func(), error) {
	return registerConfigTransform(transform, true)
}

// RegisterRuntimeConfigTransition allows the runtime owner to commit a change
// to externally managed resources when the in-process configuration is identical.
// Planning must be side-effect free. A non-nil commit function runs after config
// indexing and must leave the previous state active on error.
func RegisterRuntimeConfigTransition(transform func([]byte) ([]byte, func() error, error)) (func(), error) {
	return registerConfigTransition(transform, true)
}

func registerConfigTransform(transform func([]byte) ([]byte, error), runtimeOnly bool) (func(), error) {
	if transform == nil {
		return nil, fmt.Errorf("config transform must not be nil")
	}
	return registerConfigTransition(func(input []byte) ([]byte, func() error, error) {
		output, err := transform(input)
		return output, nil, err
	}, runtimeOnly)
}

func registerConfigTransition(transform func([]byte) ([]byte, func() error, error), runtimeOnly bool) (func(), error) {
	if transform == nil {
		return nil, fmt.Errorf("config transform must not be nil")
	}
	rawCfgMu.Lock()
	defer rawCfgMu.Unlock()
	if configTransform != nil {
		return nil, fmt.Errorf("a config transform is already registered")
	}
	registration := &registeredConfigTransform{apply: transform, runtimeOnly: runtimeOnly}
	configTransform = registration
	return func() {
		rawCfgMu.Lock()
		defer rawCfgMu.Unlock()
		if configTransform == registration {
			configTransform = nil
		}
	}, nil
}
