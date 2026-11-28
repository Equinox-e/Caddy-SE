//go:build linux && native_http_research

package vpnruntime

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
)

type nativeL4Server struct {
	name string
	plan nativePlan
}

func compileNativeL4(data []byte, directory string) ([]byte, []nativeL4Server, error) {
	return compileNativeL4For(data, directory, false)
}

func compileNativeL4For(data []byte, directory string, externalRelay bool) ([]byte, []nativeL4Server, error) {
	root, err := decode(data)
	if err != nil {
		return nil, nil, err
	}
	apps := object(root["apps"])
	l4 := object(apps["layer4"])
	if !keysOnly(l4, "servers") {
		return data, nil, nil
	}
	servers := object(l4["servers"])
	var names []string
	for name := range servers {
		names = append(names, name)
	}
	sort.Strings(names)
	var selected []nativeL4Server
	for _, name := range names {
		candidate := map[string]any{"admin": map[string]any{"disabled": true}, "apps": map[string]any{"layer4": map[string]any{"servers": map[string]any{name: servers[name]}}}}
		if logging, exists := root["logging"]; exists {
			candidate["logging"] = logging
		}
		encoded, err := json.Marshal(candidate)
		if err != nil {
			return nil, nil, err
		}
		plan, eligible := nativeEligibilityFor(encoded, directory, externalRelay)
		if !eligible {
			continue
		}
		selected = append(selected, nativeL4Server{name, plan})
		delete(servers, name)
	}
	if len(selected) == 0 {
		return data, nil, nil
	}
	encoded, err := json.Marshal(root)
	return encoded, selected, err
}

func savedNativeServers(data []byte, app string, names []string) map[string]any {
	root, _ := decode(data)
	servers := object(object(object(root["apps"])[app])["servers"])
	saved := make(map[string]any, len(names))
	for _, name := range names {
		saved[name] = servers[name]
	}
	return saved
}

func removeNativeServers(root map[string]any, app string, saved map[string]any) error {
	servers := object(object(object(root["apps"])[app])["servers"])
	for name, expected := range saved {
		current, exists := servers[name]
		a, _ := json.Marshal(expected)
		b, _ := json.Marshal(current)
		if !exists || !bytes.Equal(a, b) {
			return fmt.Errorf("native research configuration changes require a coordinated restart")
		}
		delete(servers, name)
	}
	return nil
}

func (r *nativeHTTPRuntime) startL4() error {
	for index, server := range r.l4 {
		var plan strings.Builder
		fmt.Fprintf(&plan, "BDFR3 %d %d %d\n", os.Getpid(), server.plan.matchingTimeout.Nanoseconds(), server.plan.logLevel)
		for _, route := range server.plan.routes {
			switch {
			case route.target == "":
				fmt.Fprintf(&plan, "H\t%d\t%s\n", route.port, route.host)
			case route.unix:
				fmt.Fprintf(&plan, "U\t%s\t%s\n", route.host, route.target)
			case route.proxyV2:
				fmt.Fprintf(&plan, "P\t%d\t%s\t%s\n", route.port, route.host, route.target)
			default:
				fmt.Fprintf(&plan, "T\t%d\t%s\t%s\n", route.port, route.host, route.target)
			}
		}
		path := filepath.Join(r.directory, fmt.Sprintf("l4-front-%d.routes", index))
		if err := os.WriteFile(path, []byte(plan.String()), 0600); err != nil {
			return err
		}
		lc := net.ListenConfig{}
		lc.SetMultipathTCP(false)
		listener, err := lc.Listen(context.Background(), "tcp", server.plan.listen)
		if err != nil {
			return err
		}
		tcp, ok := listener.(*net.TCPListener)
		if !ok {
			listener.Close()
			return fmt.Errorf("native L4 listener is not TCP")
		}
		file, err := tcp.File()
		if err != nil {
			listener.Close()
			return err
		}
		command := exec.Command(r.router, "3", path, r.directory, "--frontend-only")
		command.ExtraFiles = []*os.File{file}
		_, err = r.spawn(command, nil, false)
		file.Close()
		listener.Close()
		if err != nil {
			return err
		}
	}
	return nil
}
