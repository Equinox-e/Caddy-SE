//go:build linux && native_http_research

package main

import (
	"encoding/json"

	"github.com/caddyserver/caddy/v2/caddyconfig"
)

const controllerAdapterCommand = "_bedolaga-caddyfile-adapter"

type controllerAdapterRequest struct {
	Body    []byte
	Options map[string]any
}

type controllerAdapterReply struct {
	Config   json.RawMessage
	Warnings []caddyconfig.Warning
	Error    string
}
