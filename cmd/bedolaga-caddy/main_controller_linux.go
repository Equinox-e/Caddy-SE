//go:build linux && native_http_research && native_http_controller

package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"caddy/internal/vpnruntime"
	"github.com/caddyserver/caddy/v2/caddyconfig"
)

func main() {
	if len(os.Args) != 12 || os.Args[1] != "--bedolaga-adapter-parent" ||
		!filepath.IsAbs(os.Args[2]) || os.Args[3] != "vpn" ||
		os.Args[4] != "--config" || !strings.HasPrefix(os.Args[5], "/proc/self/fd/") ||
		os.Args[6] != "--xray-config" || os.Args[8] != "--xray" || os.Args[10] != "--supervisor" {
		fmt.Fprintln(os.Stderr, "invalid compact controller launch request")
		os.Exit(1)
	}
	caddyconfig.RegisterAdapter("caddyfile", controllerCaddyfileAdapter{binary: os.Args[2]})
	if err := vpnruntime.Run(os.Args[5], "", os.Args[7], os.Args[9], os.Args[11]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}

type controllerCaddyfileAdapter struct{ binary string }

func (a controllerCaddyfileAdapter) Adapt(body []byte, options map[string]any) ([]byte, []caddyconfig.Warning, error) {
	input, err := json.Marshal(controllerAdapterRequest{Body: body, Options: options})
	if err != nil {
		return nil, nil, err
	}
	cmd := exec.Command(a.binary, controllerAdapterCommand)
	cmd.Stdin = bytes.NewReader(input)
	output, err := cmd.Output()
	if err != nil {
		var exit *exec.ExitError
		if errors.As(err, &exit) && len(exit.Stderr) != 0 {
			return nil, nil, fmt.Errorf("Caddyfile helper: %w: %s", err, strings.TrimSpace(string(exit.Stderr)))
		}
		return nil, nil, fmt.Errorf("Caddyfile helper: %w", err)
	}
	var reply controllerAdapterReply
	if err := json.Unmarshal(output, &reply); err != nil {
		return nil, nil, fmt.Errorf("decoding Caddyfile helper reply: %w", err)
	}
	if reply.Error != "" {
		return nil, nil, errors.New(reply.Error)
	}
	if len(reply.Config) == 0 {
		return nil, nil, fmt.Errorf("Caddyfile helper returned no configuration")
	}
	return reply.Config, reply.Warnings, nil
}
