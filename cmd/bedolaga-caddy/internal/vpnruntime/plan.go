// Package vpnruntime prepares a private runtime copy of ordinary Caddy and
// stock Xray configurations. Input files and the Xray executable stay unchanged.
package vpnruntime

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"path/filepath"
	"sort"
	"strconv"
)

type Plan struct {
	Caddy, Xray []byte
	Ports       []int
}

func decode(data []byte) (map[string]any, error) {
	var value map[string]any
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	if err := d.Decode(&value); err != nil {
		return nil, err
	}
	if value == nil {
		return nil, fmt.Errorf("configuration must be an object")
	}
	var extra any
	if err := d.Decode(&extra); err != io.EOF {
		return nil, fmt.Errorf("unexpected trailing configuration data")
	}
	return value, nil
}
func object(v any) map[string]any { m, _ := v.(map[string]any); return m }
func array(v any) []any           { a, _ := v.([]any); return a }
func text(v any) string           { s, _ := v.(string); return s }
func port(v any) int {
	s := text(v)
	if n, ok := v.(json.Number); ok {
		s = string(n)
	}
	n, err := strconv.Atoi(s)
	if err != nil || n < 1 || n > 65535 {
		return 0
	}
	return n
}
func loopback(host string) bool { return host == "localhost" || net.ParseIP(host).IsLoopback() }

type proxyReference struct {
	handler map[string]any
	ports   []int
	safe    bool
}

// Prepare only converts fixed single-upstream raw TCP routes to private VPN
// listeners. Shared ports with an unsafe route remain on the ordinary proxy path.
func Prepare(caddyJSON, xrayJSON []byte, directory string) (Plan, error) {
	var plan Plan
	config, err := decode(caddyJSON)
	if err != nil {
		return plan, fmt.Errorf("Caddy config: %w", err)
	}
	backend, err := decode(xrayJSON)
	if err != nil {
		return plan, fmt.Errorf("Xray config: %w", err)
	}
	listeners := map[int]map[string]any{}
	duplicate := map[int]bool{}
	for _, raw := range array(backend["inbounds"]) {
		in := object(raw)
		p := port(in["port"])
		if p == 0 {
			continue
		}
		if _, ok := listeners[p]; ok {
			duplicate[p] = true
		}
		listeners[p] = in
	}
	eligible := map[int]map[string]any{}
	for p, in := range listeners {
		protocol := text(in["protocol"])
		network := text(object(in["streamSettings"])["network"])
		if !duplicate[p] && (protocol == "vless" || protocol == "trojan") && loopback(text(in["listen"])) {
			switch network {
			case "", "tcp", "raw", "xhttp", "grpc", "ws", "httpupgrade", "h2":
				eligible[p] = in
			}
		}
	}
	var references []proxyReference
	var visitRoutes func([]any, bool)
	visitRoutes = func(routes []any, inherited bool) {
		for _, raw := range routes {
			route := object(raw)
			safe := inherited
			for _, set := range array(route["match"]) {
				for name := range object(set) {
					if name != "tls" && name != "remote_ip" && name != "local_ip" {
						safe = false
					}
				}
			}
			for _, item := range array(route["handle"]) {
				h := object(item)
				switch text(h["handler"]) {
				case "subroute":
					visitRoutes(array(h["routes"]), safe)
				case "proxy":
					ref := proxyReference{handler: h, safe: safe && h["load_balancing"] == nil && h["health_checks"] == nil && h["kernel_bidir"] != true}
					upstreams := array(h["upstreams"])
					if len(upstreams) != 1 {
						ref.safe = false
					}
					for _, u := range upstreams {
						up := object(u)
						dials := array(up["dial"])
						if len(dials) != 1 || up["tls"] != nil {
							ref.safe = false
						}
						for _, dial := range dials {
							host, ps, e := net.SplitHostPort(text(dial))
							p := port(ps)
							if e != nil || p == 0 || !loopback(host) {
								ref.safe = false
							}
							if p != 0 {
								ref.ports = append(ref.ports, p)
							}
						}
					}
					if len(ref.ports) != 1 {
						ref.safe = false
					}
					if pp := text(h["proxy_protocol"]); pp != "" && pp != "v1" && pp != "v2" {
						ref.safe = false
					}
					references = append(references, ref)
				default:
					safe = false
				}
			}
		}
	}
	// Traverse server/wrapper containers, but leave handler sequencing to visitRoutes.
	var findRoutes func(any)
	findRoutes = func(v any) {
		switch node := v.(type) {
		case map[string]any:
			if routes, ok := node["routes"].([]any); ok {
				visitRoutes(routes, true)
			}
			for key, child := range node {
				if key != "routes" {
					findRoutes(child)
				}
			}
		case []any:
			for _, child := range node {
				findRoutes(child)
			}
		}
	}
	findRoutes(config)
	blocked := map[int]bool{}
	for _, ref := range references {
		if !ref.safe {
			if len(ref.ports) == 0 {
				return plan, fmt.Errorf("unresolved proxy target prevents safe shared-listener planning")
			}
			for _, p := range ref.ports {
				blocked[p] = true
			}
		}
	}
	managed := map[int]bool{}
	for _, ref := range references {
		if !ref.safe {
			continue
		}
		p := ref.ports[0]
		if eligible[p] == nil || blocked[p] {
			continue
		}
		socket := filepath.Join(directory, strconv.Itoa(p)+".sock")
		// Linux sockaddr_un reserves its last byte for the terminating NUL.
		// Reject before either application starts, rather than timing out while
		// the supervisor tries to create an unrepresentable inbox path.
		if len(socket) >= 108 {
			return plan, fmt.Errorf("runtime directory too long for a private Unix handoff socket (maximum 107 path bytes)")
		}
		ref.handler["fd_handoff_socket"] = socket
		delete(ref.handler, "proxy_protocol")
		managed[p] = true
	}
	if len(managed) == 0 {
		return plan, fmt.Errorf("no eligible fixed loopback VPN routes; input configurations were not changed")
	}
	for p := range managed {
		if opt := object(object(eligible[p]["streamSettings"])["sockopt"]); opt != nil {
			delete(opt, "acceptProxyProtocol")
		}
		plan.Ports = append(plan.Ports, p)
	}
	sort.Ints(plan.Ports)
	plan.Caddy, err = json.Marshal(config)
	if err != nil {
		return plan, err
	}
	plan.Xray, err = json.Marshal(backend)
	return plan, err
}
