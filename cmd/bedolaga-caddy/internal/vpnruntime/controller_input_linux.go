//go:build linux && native_http_research && native_http_controller

package vpnruntime

import (
	"os"
	"strconv"
	"strings"

	"golang.org/x/sys/unix"
)

func init() { controllerOnly = true }

func loadVPNConfig(path, _ string) ([]byte, error) {
	defer closeNativeConfigSnapshot(path)
	return os.ReadFile(path)
}

func closeNativeConfigSnapshot(path string) {
	text, ok := strings.CutPrefix(path, "/proc/self/fd/")
	if !ok {
		return
	}
	fd, err := strconv.Atoi(text)
	if err != nil || fd < 3 {
		return
	}
	if target, err := os.Readlink(path); err == nil && target == "/memfd:bedolaga-controller (deleted)" {
		_ = unix.Close(fd)
	}
}
