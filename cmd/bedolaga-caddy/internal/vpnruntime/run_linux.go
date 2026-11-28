//go:build linux

package vpnruntime

import (
	"fmt"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/caddyserver/caddy/v2"
	"github.com/caddyserver/caddy/v2/runtimeconfig"
)

// Run serves Caddy in this process and supervises one unchanged stock backend.
// Runtime copies are private; no GC/peek/UID performance knobs are injected.
func Run(config, adapter, xrayConfig, xrayBinary, supervisor string) error {
	caddyJSON, err := loadVPNConfig(config, adapter)
	if err != nil {
		return err
	}
	xrayJSON, err := os.ReadFile(xrayConfig)
	if err != nil {
		return err
	}
	dir, err := os.MkdirTemp("", "bedolaga-vpn-")
	if err != nil {
		return err
	}
	defer os.RemoveAll(dir)
	plan, err := Prepare(caddyJSON, xrayJSON, dir)
	if err != nil {
		return err
	}
	if terminalHTTP != nil {
		residual, httpServers, err := terminalHTTP(plan.Caddy)
		if err != nil {
			return err
		}
		if len(httpServers) != 0 {
			terminal := plan
			terminal.Caddy = residual
			if selected, err := runNative(terminal, dir, xrayBinary, supervisor, httpServers); selected {
				return err
			}
		}
	}
	var extension runtimeExtension
	if prepareRuntimeExtension != nil {
		plan.Caddy, extension, err = prepareRuntimeExtension(plan.Caddy, dir)
		if err != nil {
			return err
		}
	}
	if execRuntimeController != nil && extension != nil {
		if err := execRuntimeController(plan.Caddy, caddyJSON, dir, xrayConfig, xrayBinary, supervisor); err != nil {
			return err
		}
	}
	reloadTransform := newReloadTransform(xrayJSON, plan.Xray, plan.Ports, dir, xrayConfig)
	loadJSON := plan.Caddy
	if extension != nil {
		loadJSON = caddyJSON
	}
	backendFile := filepath.Join(dir, "xray.json")
	if err = os.WriteFile(backendFile, plan.Xray, 0600); err != nil {
		return err
	}
	plan.Xray = nil
	xrayJSON = nil
	caddyJSON = nil
	ports := make([]string, len(plan.Ports))
	for i, p := range plan.Ports {
		ports[i] = strconv.Itoa(p)
	}
	xrayBinary, err = filepath.Abs(xrayBinary)
	if err != nil {
		return err
	}
	supervisor, err = filepath.Abs(supervisor)
	if err != nil {
		return err
	}
	// The native frontend is selected only for the narrowly validated literal-SNI
	// handoff profile. Unsupported configurations continue through the complete
	// in-process Caddy path below.
	if extension == nil {
		if selected, nativeErr := runNative(plan, dir, xrayBinary, supervisor, nil); selected {
			return nativeErr
		}
	}
	var removeTransform func()
	var changes chan runtimeChange
	var shuttingDown chan struct{}
	if extension == nil {
		removeTransform, err = caddy.RegisterConfigTransform(reloadTransform)
	} else {
		changes = make(chan runtimeChange)
		shuttingDown = make(chan struct{})
		removeTransform, err = caddy.RegisterRuntimeConfigTransition(func(input []byte) ([]byte, func() error, error) {
			prepared, err := reloadTransform(input)
			if err != nil {
				return nil, nil, err
			}
			output, commit, err := extension.PlanReload(prepared)
			if err != nil || commit == nil {
				return output, nil, err
			}
			return output, func() error {
				request := runtimeChange{commit: commit, result: make(chan error)}
				select {
				case <-shuttingDown:
					return fmt.Errorf("VPN runtime is shutting down")
				case changes <- request:
					return <-request.result
				}
			}, nil
		})
	}
	if err != nil {
		return err
	}
	defer removeTransform()
	// Linux parent-death signaling follows the creating thread; keep it alive
	// for the complete backend lifetime, including graceful shutdown.
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	cmd := exec.Command(supervisor, dir, strings.Join(ports, ","), xrayBinary, "run", "-config", backendFile)
	cmd.Stdout = os.Stdout
	cmd.Stderr = os.Stderr
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true, Pdeathsig: syscall.SIGTERM}
	if err = cmd.Start(); err != nil {
		return err
	}
	done := make(chan struct{})
	var backendErr error
	go func() { backendErr = cmd.Wait(); close(done) }()
	defer func() {
		select {
		case <-done:
			return
		default:
		}
		_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGTERM)
		select {
		case <-done:
		case <-time.After(3 * time.Second):
			_ = syscall.Kill(-cmd.Process.Pid, syscall.SIGKILL)
			<-done
		}
	}()
	deadline := time.Now().Add(5 * time.Second)
	for {
		select {
		case <-done:
			return fmt.Errorf("backend stopped during startup: %v", backendErr)
		default:
		}
		ready := true
		for _, p := range plan.Ports {
			st, e := os.Lstat(filepath.Join(dir, strconv.Itoa(p)+".sock"))
			if e != nil || st.Mode()&os.ModeSocket == 0 {
				ready = false
				break
			}
		}
		if ready {
			break
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("backend sockets did not become ready")
		}
		time.Sleep(10 * time.Millisecond)
	}
	undo := runtimeconfig.ConfigureLimits(caddy.Log())
	if undo != nil {
		defer undo()
	}
	signals := make(chan os.Signal, 1)
	signal.Notify(signals, syscall.SIGINT, syscall.SIGTERM)
	defer signal.Stop(signals)
	loaded := false
	defer func() {
		if extension != nil {
			close(shuttingDown)
			extension.Close()
		}
		if loaded {
			caddy.Stop()
		}
	}()
	if err = caddy.Load(loadJSON, true); err != nil {
		return err
	}
	loaded = true
	plan.Caddy = nil
	loadJSON = nil
	var extensionDone <-chan error
	if extension != nil {
		if err = extension.Start(); err != nil {
			return err
		}
		extensionDone = extension.Done()
	}
	for {
		select {
		case <-signals:
			return nil
		case <-done:
			return fmt.Errorf("backend stopped: %v", backendErr)
		case err := <-extensionDone:
			return fmt.Errorf("frontend extension stopped: %w", err)
		case request := <-changes:
			// Worker creation stays on this thread so Pdeathsig follows Run.
			request.result <- request.commit()
		}
	}
}

type runtimeChange struct {
	commit func() error
	result chan error
}
