//go:build linux && native_http_research && !native_http_controller

package vpnruntime

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/signal"
	"runtime"
	"syscall"

	"github.com/caddyserver/caddy/v2"
	"github.com/caddyserver/caddy/v2/runtimeconfig"
)

// RunRelay serves the submitted configuration without owning any VPN backend.
func RunRelay(config, adapter, router string) error {
	input, err := loadVPNConfig(config, adapter)
	if err != nil {
		return err
	}
	_, servers, err := compileNativeL4For(input, "", true)
	if err != nil {
		return err
	}

	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGINT, syscall.SIGTERM)
	defer signal.Stop(signals)
	if undo := runtimeconfig.ConfigureLimits(caddy.Log()); undo != nil {
		defer undo()
	}

	var workerDone <-chan error
	if len(servers) != 0 {
		directory, err := os.MkdirTemp("", "bedolaga-vpn-relay-")
		if err != nil {
			return err
		}
		defer os.RemoveAll(directory)
		names := make([]string, 0, len(servers))
		for _, server := range servers {
			names = append(names, server.name)
		}
		saved := savedNativeServers(input, "layer4", names)
		remove, err := caddy.RegisterRuntimeConfigTransform(func(data []byte) ([]byte, error) {
			root, err := decode(data)
			if err != nil {
				return nil, err
			}
			if err := removeNativeServers(root, "layer4", saved); err != nil {
				return nil, err
			}
			return json.Marshal(root)
		})
		if err != nil {
			return err
		}
		defer remove()

		// Parent death signaling stays attached to the thread that starts the workers.
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()
		frontend := &nativeHTTPRuntime{router: router, directory: directory, l4: servers, done: make(chan error, 1)}
		cleanup := func() {
			frontend.Close()
			_ = os.RemoveAll(directory)
		}
		defer cleanup()
		caddy.OnExit(func(context.Context) { cleanup() })
		if err := frontend.startL4(); err != nil {
			return fmt.Errorf("starting native VPN relay: %w", err)
		}
		workerDone = frontend.Done()
	}

	if err := caddy.Load(input, true); err != nil {
		return err
	}
	defer caddy.Stop()
	select {
	case <-signals:
		return nil
	case err := <-workerDone:
		return fmt.Errorf("VPN relay stopped: %w", err)
	}
}
