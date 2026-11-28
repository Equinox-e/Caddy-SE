//go:build linux && native_http_research && !native_http_controller

package vpnruntime

import (
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"

	"github.com/caddyserver/caddy/v2"
	"go.uber.org/zap"
	"golang.org/x/sys/unix"
)

func init() { execRuntimeController = execController }

func execController(residual, submitted []byte, dir, xrayConfig, xray, supervisor string) error {
	_, eligible, err := controllerConfig(residual)
	if err != nil || !eligible {
		return err
	}
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	binary := filepath.Join(filepath.Dir(exe), "caddy-vpn-control")
	info, err := os.Stat(binary)
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	if !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 {
		return nil
	}
	fd, err := unix.MemfdCreate("bedolaga-controller", unix.MFD_CLOEXEC|unix.MFD_ALLOW_SEALING)
	if err != nil {
		caddy.Log().Warn("native controller snapshot unavailable", zap.Error(err))
		return nil
	}
	file := os.NewFile(uintptr(fd), "native controller configuration")
	defer file.Close()
	if _, err := file.Write(submitted); err != nil {
		return err
	}
	if _, err := file.Seek(0, io.SeekStart); err != nil {
		return err
	}
	if _, err := unix.FcntlInt(uintptr(fd), unix.F_ADD_SEALS, unix.F_SEAL_WRITE|unix.F_SEAL_GROW|unix.F_SEAL_SHRINK|unix.F_SEAL_SEAL); err != nil {
		return err
	}
	if _, err := unix.FcntlInt(uintptr(fd), unix.F_SETFD, 0); err != nil {
		return err
	}
	// The replacement plans in its own directory. At this point the parent
	// has only inspected the configuration and has no sockets or child jobs.
	if err := os.Remove(dir); err != nil {
		return err
	}
	args := []string{binary, "--bedolaga-adapter-parent", exe, "vpn", "--config", "/proc/self/fd/" + strconv.Itoa(fd),
		"--xray-config", xrayConfig, "--xray", xray, "--supervisor", supervisor}
	err = unix.Exec(binary, args, os.Environ())
	if recreate := os.Mkdir(dir, 0700); recreate != nil {
		return fmt.Errorf("starting native controller: %v; restoring runtime directory: %w", err, recreate)
	}
	caddy.Log().Warn("native controller executable unavailable", zap.Error(err))
	return nil
}
