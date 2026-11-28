//go:build linux && !native_http_controller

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
	directory := filepath.Dir(exe)
	flags := flag.NewFlagSet("vpn", flag.ContinueOnError)
	flags.String("config", "", "Caddy configuration file")
	flags.String("adapter", "", "Caddy configuration adapter")
	flags.String("xray-config", "", "Stock Xray JSON configuration file")
	flags.String("xray", filepath.Join(directory, "xray"), "Stock Xray executable")
	flags.String("supervisor", filepath.Join(directory, "accept-handoff"), "Backend supervisor executable")
	caddycmd.RegisterCommand(caddycmd.Command{
		Name: "vpn", Usage: "--config <file> --xray-config <file>", Short: "Run Caddy and stock Xray with automatic TCP handoff",
		Flags: flags, Func: func(f caddycmd.Flags) (int, error) {
			if f.String("config") == "" || f.String("xray-config") == "" {
				return 2, os.ErrInvalid
			}
			if err := vpnruntime.Run(f.String("config"), f.String("adapter"), f.String("xray-config"), f.String("xray"), f.String("supervisor")); err != nil {
				return 1, err
			}
			return 0, nil
		},
	})
}
