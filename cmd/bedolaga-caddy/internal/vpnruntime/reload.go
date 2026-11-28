package vpnruntime

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strconv"
)

// newReloadTransform binds all future frontend changes to the already running
// backend plan. Backend changes require a coordinated process restart.
func newReloadTransform(original, prepared []byte, ports []int, directory, source string) func([]byte) ([]byte, error) {
	originalHash, preparedHash := sha256.Sum256(original), sha256.Sum256(prepared)
	ports = slices.Clone(ports)
	sockets := make(map[string]int, len(ports))
	for _, p := range ports {
		sockets[filepath.Join(directory, strconv.Itoa(p)+".sock")] = p
	}
	return func(input []byte) ([]byte, error) {
		current, err := os.ReadFile(source)
		if err != nil {
			return nil, fmt.Errorf("reading managed backend source: %w", err)
		}
		if sha256.Sum256(current) != originalHash {
			return nil, fmt.Errorf("managed backend source changed; restart the VPN runtime")
		}
		config, err := decode(input)
		if err != nil {
			return nil, err
		}
		// GET /config returns the private runtime form. Normalize only our exact
		// sockets with matching loopback targets, then prepare it again. Accepting
		// arbitrary paths could divert descriptors outside the managed backend.
		var normalize func(any) error
		normalize = func(value any) error {
			switch node := value.(type) {
			case map[string]any:
				if socket, exists := node["fd_handoff_socket"]; exists {
					p := sockets[text(socket)]
					upstreams := array(node["upstreams"])
					if text(node["handler"]) != "proxy" || p == 0 || len(upstreams) != 1 || node["proxy_protocol"] != nil {
						return fmt.Errorf("unrecognized managed handoff route")
					}
					dials := array(object(upstreams[0])["dial"])
					if len(dials) != 1 {
						return fmt.Errorf("managed handoff target changed")
					}
					host, ps, err := net.SplitHostPort(text(dials[0]))
					if err != nil || !loopback(host) || port(ps) != p {
						return fmt.Errorf("managed handoff target changed")
					}
					delete(node, "fd_handoff_socket")
				}
				for _, child := range node {
					if err := normalize(child); err != nil {
						return err
					}
				}
			case []any:
				for _, child := range node {
					if err := normalize(child); err != nil {
						return err
					}
				}
			}
			return nil
		}
		if err := normalize(config); err != nil {
			return nil, err
		}
		input, err = json.Marshal(config)
		if err != nil {
			return nil, err
		}
		// Read the unchanged source only while reloading; do not retain another
		// complete client configuration for the lifetime of the Go frontend.
		plan, err := Prepare(input, current, directory)
		if err != nil {
			return nil, err
		}
		if !slices.Equal(plan.Ports, ports) || sha256.Sum256(plan.Xray) != preparedHash {
			return nil, fmt.Errorf("managed backend listener set changed; restart the VPN runtime")
		}
		return plan.Caddy, nil
	}
}
