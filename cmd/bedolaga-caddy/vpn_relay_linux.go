//go:build linux && native_http_research && !native_http_controller

package main

import (
	"flag"
	"os"
	"path/filepath"

	"caddy/internal/vpnruntime"
	caddycmd "github.com/caddyserver/caddy/v2/cmd"
)

func init() {
	exe, _ := os.Executable()
	flags := flag.NewFlagSet("vpn-relay", flag.ContinueOnError)
	flags.String("config", "", "Caddy configuration file")
	flags.String("adapter", "", "Caddy configuration adapter")
	flags.String("router", filepath.Join(filepath.Dir(exe), "native-router-front"), "Native router executable")
	caddycmd.RegisterCommand(caddycmd.Command{
		Name: "vpn-relay", Usage: "--config <file>", Short: "Run Caddy with native TCP relay to an external VPN backend",
		Flags: flags, Func: func(f caddycmd.Flags) (int, error) {
			if f.String("config") == "" {
				return 2, os.ErrInvalid
			}
			if err := vpnruntime.RunRelay(f.String("config"), f.String("adapter"), f.String("router")); err != nil {
				return 1, err
			}
			return 0, nil
		},
	})
}
