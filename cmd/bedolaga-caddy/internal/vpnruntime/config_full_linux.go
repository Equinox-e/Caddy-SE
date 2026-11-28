//go:build linux && !native_http_controller

package vpnruntime

import caddycmd "github.com/caddyserver/caddy/v2/cmd"

func loadVPNConfig(path, adapter string) ([]byte, error) {
	config, _, _, err := caddycmd.LoadConfig(path, adapter)
	return config, err
}
