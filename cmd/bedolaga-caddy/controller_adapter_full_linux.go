//go:build linux && native_http_research && !native_http_controller

package main

import (
	"encoding/json"
	"fmt"
	"os"

	"github.com/caddyserver/caddy/v2/caddyconfig"
)

func init() { runControllerHelper = serveControllerAdapter }

func serveControllerAdapter() bool {
	if len(os.Args) != 2 || os.Args[1] != controllerAdapterCommand {
		return false
	}
	if err := writeControllerAdaptation(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	return true
}

func writeControllerAdaptation() error {
	var request controllerAdapterRequest
	if err := json.NewDecoder(os.Stdin).Decode(&request); err != nil {
		return err
	}
	adapter := caddyconfig.GetAdapter("caddyfile")
	if adapter == nil {
		return fmt.Errorf("full Caddy has no Caddyfile adapter")
	}
	config, warnings, err := adapter.Adapt(request.Body, request.Options)
	if err != nil {
		return json.NewEncoder(os.Stdout).Encode(controllerAdapterReply{Error: err.Error()})
	}
	return json.NewEncoder(os.Stdout).Encode(controllerAdapterReply{Config: config, Warnings: warnings})
}
