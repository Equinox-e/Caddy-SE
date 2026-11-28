//go:build linux && native_http_research

package vpnruntime

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/caddyserver/caddy/v2"
	"golang.org/x/sys/unix"
)

type nativeHTTPRoute struct {
	name, network, listen, upstream string
	port                            int
	static                          bool
	body                            string
	bodyType                        byte
	tls                             nativeHTTPTLS
}

// This compiler does not activate the default image. It selects a single
// unconditional default reverse-proxy chain on plaintext TCP, retaining all
// unsupported servers and every other app in the complete Go runtime.
func compileNativeHTTP(data []byte) ([]byte, []nativeHTTPRoute, error) {
	return compileNativeHTTPServers(data, false)
}

func compileNativeHTTPServers(data []byte, allowHTTPSPort bool) ([]byte, []nativeHTTPRoute, error) {
	root, err := decode(data)
	if err != nil {
		return nil, nil, err
	}
	apps := object(root["apps"])
	http := object(apps["http"])
	if !keysOnly(http, "servers") || apps["tls"] != nil {
		return data, nil, nil
	}
	servers := object(http["servers"])
	var names []string
	for name := range servers {
		names = append(names, name)
	}
	sort.Strings(names)
	var selected []nativeHTTPRoute
	for _, name := range names {
		server := object(servers[name])
		if !keysOnly(server, "listen", "routes") {
			continue
		}
		listen := array(server["listen"])
		if len(listen) != 1 {
			continue
		}
		address, err := caddy.ParseNetworkAddress(text(listen[0]))
		if err != nil || (address.Network != "tcp" && address.Network != "tcp4" && address.Network != "tcp6") ||
			address.StartPort == 0 || address.StartPort != address.EndPort || (address.StartPort == 443 && !allowHTTPSPort) {
			continue
		}
		if address.Host != "" {
			if _, err := netip.ParseAddr(address.Host); err != nil {
				continue
			}
		}
		handler, ok := soleNativeHTTPHandler(server["routes"], 0)
		if !ok {
			continue
		}
		if text(handler["handler"]) == "static_response" {
			body, ok := handler["body"].(string)
			if handler["body"] == nil {
				body, ok = "", true
			}
			if !ok || len(body) > 2048 || strings.ContainsAny(body, "{}") {
				continue
			}
			status := handler["status_code"]
			if status != nil && status != "200" && status != json.Number("200") {
				continue
			}
			var bodyType byte
			if body != "" {
				bodyType = 1
				trimmed := strings.TrimSpace(body)
				if len(trimmed) > 2 && trimmed[0] == '[' && trimmed[len(trimmed)-1] == ']' && json.Valid([]byte(trimmed)) {
					bodyType = 2
				}
			}
			selected = append(selected, nativeHTTPRoute{name: name, network: address.Network, listen: net.JoinHostPort(address.Host, strconv.Itoa(int(address.StartPort))), static: true, body: body, bodyType: bodyType})
			delete(servers, name)
			continue
		}
		upstreams := array(handler["upstreams"])
		if len(upstreams) != 1 || !keysOnly(object(upstreams[0]), "dial") {
			continue
		}
		host, ps, err := net.SplitHostPort(text(object(upstreams[0])["dial"]))
		ip := net.ParseIP(host)
		p := port(ps)
		if err != nil || p == 0 || ip == nil || ip.To4() == nil || !ip.IsLoopback() {
			continue
		}
		selected = append(selected, nativeHTTPRoute{name: name, network: address.Network, listen: net.JoinHostPort(address.Host, strconv.Itoa(int(address.StartPort))), upstream: ip.String(), port: p})
		delete(servers, name)
	}
	if len(selected) == 0 {
		return data, nil, nil
	}
	residual, err := json.Marshal(root)
	return residual, selected, err
}

func soleNativeHTTPHandler(raw any, depth int) (map[string]any, bool) {
	if depth > 32 {
		return nil, false
	}
	routes := array(raw)
	if len(routes) != 1 {
		return nil, false
	}
	route := object(routes[0])
	if !keysOnly(route, "handle", "terminal") {
		return nil, false
	}
	if raw, exists := route["terminal"]; exists {
		if _, ok := raw.(bool); !ok {
			return nil, false
		}
	}
	handlers := array(route["handle"])
	if len(handlers) != 1 {
		return nil, false
	}
	h := object(handlers[0])
	if text(h["handler"]) == "subroute" && keysOnly(h, "handler", "routes") {
		return soleNativeHTTPHandler(h["routes"], depth+1)
	}
	if text(h["handler"]) == "static_response" {
		return h, keysOnly(h, "handler", "body", "status_code")
	}
	return h, text(h["handler"]) == "reverse_proxy" && keysOnly(h, "handler", "upstreams")
}

type nativeHTTPWorker struct {
	command      *exec.Cmd
	done         chan struct{}
	control      *net.UnixConn
	expectedExit atomic.Bool
}

type nativeHTTPRuntime struct {
	router      string
	directory   string
	l4          []nativeL4Server
	savedL4     map[string]any
	binary      string
	tlsBinary   string
	h2Binary    string
	routes      []nativeHTTPRoute
	hash        [32]byte
	workers     []*nativeHTTPWorker
	httpWorkers [][]*nativeHTTPWorker
	listeners   [][]*os.File
	done        chan error
	closing     atomic.Bool
	close       sync.Once
}

func (r *nativeHTTPRuntime) PlanReload(input []byte) ([]byte, func() error, error) {
	root, err := decode(input)
	if err != nil {
		return nil, nil, err
	}
	if err := removeNativeServers(root, "layer4", r.savedL4); err != nil {
		return nil, nil, err
	}
	canonical, err := json.Marshal(root)
	if err != nil {
		return nil, nil, err
	}
	var changes []int
	var routes []nativeHTTPRoute
	if len(r.routes) != 0 {
		canonical, routes, err = compileManagedNativeHTTP(canonical, r.tlsBinary != "", r.h2Binary != "")
		if err != nil {
			return nil, nil, err
		}
		if len(routes) != len(r.routes) {
			return nil, nil, fmt.Errorf("native HTTP listener changes require a coordinated restart")
		}
		for i, route := range routes {
			old := r.routes[i]
			if route.name != old.name || route.listen != old.listen || route.network != old.network ||
				route.tls.protocol != old.tls.protocol {
				return nil, nil, fmt.Errorf("native HTTP listener changes require a coordinated restart")
			}
			if route != old {
				changes = append(changes, i)
			}
		}
	}
	if controllerOnly {
		var eligible bool
		canonical, eligible, err = controllerConfig(canonical)
		if err != nil || !eligible {
			return nil, nil, fmt.Errorf("controller reload requires native applications")
		}
	}
	if sha256.Sum256(canonical) != r.hash {
		return nil, nil, fmt.Errorf("native HTTP research configuration changes require a coordinated restart")
	}
	if len(changes) == 0 {
		return canonical, nil, nil
	}
	return canonical, func() error { return r.replaceHTTPWorkers(routes, changes) }, nil
}

func (r *nativeHTTPRuntime) spawn(cmd *exec.Cmd, control *net.UnixConn, standby bool) (*nativeHTTPWorker, error) {
	cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true, Pdeathsig: syscall.SIGTERM}
	if err := cmd.Start(); err != nil {
		return nil, err
	}
	worker := &nativeHTTPWorker{command: cmd, done: make(chan struct{}), control: control}
	worker.expectedExit.Store(standby)
	r.workers = append(r.workers, worker)
	go func() {
		err := cmd.Wait()
		close(worker.done)
		if !r.closing.Load() && !worker.expectedExit.Load() {
			r.workerError(fmt.Errorf("native worker exited: %v", err))
		}
	}()
	return worker, nil
}

func (r *nativeHTTPRuntime) workerError(err error) {
	select {
	case r.done <- err:
	default:
	}
}

func nativeHTTPControl() (*net.UnixConn, *os.File, error) {
	fds, err := syscall.Socketpair(syscall.AF_UNIX, syscall.SOCK_SEQPACKET|syscall.SOCK_CLOEXEC, 0)
	if err != nil {
		return nil, nil, err
	}
	local := os.NewFile(uintptr(fds[0]), "native-http-control")
	defer local.Close()
	peer := os.NewFile(uintptr(fds[1]), "native-http-worker-control")
	conn, err := net.FileConn(local)
	if err != nil {
		peer.Close()
		return nil, nil, err
	}
	return conn.(*net.UnixConn), peer, nil
}

func (w *nativeHTTPWorker) exchange(command, expected byte) error {
	if err := w.control.SetDeadline(time.Now().Add(3 * time.Second)); err != nil {
		return err
	}
	if command != 0 {
		if _, err := w.control.Write([]byte{command}); err != nil {
			return err
		}
	}
	var reply [2]byte
	n, err := w.control.Read(reply[:])
	if err != nil {
		return err
	}
	if n != 1 || reply[0] != expected {
		return fmt.Errorf("unexpected native HTTP worker acknowledgment")
	}
	return nil
}

func (r *nativeHTTPRuntime) prepareHTTPWorkers(listeners []*os.File, route nativeHTTPRoute, standby bool) ([]*nativeHTTPWorker, error) {
	binary := r.binary
	args := []string{"--listen-fd", "3", route.upstream, strconv.Itoa(route.port)}
	files := []*os.File{nil}
	if route.tls.certificate != "" {
		cert, key, err := route.tls.snapshot()
		if err != nil {
			return nil, err
		}
		defer cert.Close()
		defer key.Close()
		binary = r.tlsBinary
		if route.tls.protocol == "h2" {
			binary = r.h2Binary
		}
		args[0] = "--tls-fd"
		args = append(args, "/proc/self/fd/4", "/proc/self/fd/5")
		files = append(files, cert, key)
	}
	if route.static {
		body, err := os.CreateTemp("", "native-http-body-")
		if err != nil {
			return nil, err
		}
		defer os.Remove(body.Name())
		defer body.Close()
		if _, err = body.Write(append([]byte{route.bodyType}, route.body...)); err != nil {
			return nil, err
		}
		if _, err = body.Seek(0, 0); err != nil {
			return nil, err
		}
		args = []string{"--static-fd", "3", "4"}
		files = append(files, body)
	}
	workers := make([]*nativeHTTPWorker, 0, len(listeners))
	for slot, listener := range listeners {
		control, peer, err := nativeHTTPControl()
		if err != nil {
			return workers, err
		}
		cmd := exec.Command(binary, append(args, "--control-fd", strconv.Itoa(3+len(files)))...)
		if route.tls.protocol == "h1" {
			cmd.Env = append(os.Environ(), "BEDOLAGA_HTTP_WORKER_COUNT="+strconv.Itoa(len(listeners)), "BEDOLAGA_HTTP_WORKER_INDEX="+strconv.Itoa(slot))
		}
		cmd.ExtraFiles = append(slices.Clone(files), peer)
		cmd.ExtraFiles[0] = listener
		worker, err := r.spawn(cmd, control, standby)
		// Only the worker retains the peer so its exit appears as EOF.
		peer.Close()
		if err != nil {
			control.Close()
			return workers, err
		}
		workers = append(workers, worker)
		if err := worker.exchange(0, 'R'); err != nil {
			return workers, fmt.Errorf("native HTTP worker readiness: %w", err)
		}
	}
	return workers, nil
}

func duplicateHTTPListener(listener *net.TCPListener) (*os.File, error) {
	raw, err := listener.SyscallConn()
	if err != nil {
		return nil, err
	}
	var duplicate int
	var dupErr error
	if err := raw.Control(func(fd uintptr) {
		duplicate, dupErr = unix.FcntlInt(fd, unix.F_DUPFD_CLOEXEC, 0)
	}); err != nil {
		return nil, err
	}
	if dupErr != nil {
		return nil, dupErr
	}
	// TCPListener.File makes Fd (and therefore exec.ExtraFiles) switch the
	// shared socket to blocking mode. Keep the pre-existing O_NONBLOCK flag
	// even when a replacement exits before initializing its listener.
	return os.NewFile(uintptr(duplicate), "native-http-listener"), nil
}

func nativeHTTPListeners(route nativeHTTPRoute, count int) ([]*os.File, error) {
	lc := net.ListenConfig{}
	lc.SetMultipathTCP(false)
	if count > 1 {
		lc.Control = func(_, _ string, raw syscall.RawConn) error {
			var socketErr error
			if err := raw.Control(func(fd uintptr) {
				socketErr = unix.SetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_REUSEPORT, 1)
			}); err != nil {
				return err
			}
			return socketErr
		}
	}
	files := make([]*os.File, 0, count)
	address := route.listen
	for range count {
		listener, err := lc.Listen(context.Background(), route.network, address)
		if err != nil {
			return files, fmt.Errorf("native HTTP listener: %w", err)
		}
		tcp, ok := listener.(*net.TCPListener)
		if !ok {
			listener.Close()
			return files, fmt.Errorf("native HTTP listener is not TCP")
		}
		address = tcp.Addr().String()
		file, err := duplicateHTTPListener(tcp)
		listener.Close()
		if err != nil {
			return files, err
		}
		files = append(files, file)
	}
	return files, nil
}

// Run owns a locked OS thread for the complete child lifetime. Linux parent
// death signaling therefore remains attached to that live creating thread.
func (r *nativeHTTPRuntime) Start() error {
	if err := r.startL4(); err != nil {
		return err
	}
	for _, route := range r.routes {
		count := 1
		if (route.tls.protocol == "h1" || route.tls.protocol == "h2") && runtime.GOMAXPROCS(0) > 1 {
			count = 2
		}
		listeners, err := nativeHTTPListeners(route, count)
		r.listeners = append(r.listeners, listeners)
		if err != nil {
			return err
		}
		workers, err := r.prepareHTTPWorkers(listeners, route, false)
		if err != nil {
			return err
		}
		r.httpWorkers = append(r.httpWorkers, workers)
	}
	for _, workers := range r.httpWorkers {
		for _, worker := range workers {
			if err := worker.exchange('A', 'A'); err != nil {
				return fmt.Errorf("native HTTP worker activation: %w", err)
			}
		}
	}
	return nil
}

// replaceHTTPWorkers is called by Run on the same locked OS thread as Start.
func (r *nativeHTTPRuntime) replaceHTTPWorkers(routes []nativeHTTPRoute, changes []int) error {
	var ready, paused []*nativeHTTPWorker
	groups := make([][]*nativeHTTPWorker, len(changes))
	defer func() {
		r.workers = slices.DeleteFunc(r.workers, func(w *nativeHTTPWorker) bool {
			select {
			case <-w.done:
				return true
			default:
				return false
			}
		})
	}()
	abort := func(cause error) error {
		for _, w := range ready {
			w.stop()
		}
		for _, w := range paused {
			if err := w.exchange('A', 'A'); err != nil {
				failure := fmt.Errorf("restoring previous native HTTP worker: %w", err)
				r.workerError(failure)
				cause = errors.Join(cause, failure)
			}
		}
		return cause
	}
	for j, i := range changes {
		workers, err := r.prepareHTTPWorkers(r.listeners[i], routes[i], true)
		groups[j] = workers
		ready = append(ready, workers...)
		if err != nil {
			return abort(err)
		}
	}
	for _, i := range changes {
		for _, old := range r.httpWorkers[i] {
			paused = append(paused, old)
			if err := old.exchange('P', 'P'); err != nil {
				return abort(fmt.Errorf("pausing previous native HTTP worker: %w", err))
			}
		}
	}
	for _, w := range ready {
		if err := w.exchange('A', 'A'); err != nil {
			return abort(fmt.Errorf("activating replacement native HTTP worker: %w", err))
		}
	}
	for _, w := range ready {
		select {
		case <-w.done:
			return abort(fmt.Errorf("replacement native HTTP worker exited during activation"))
		default:
		}
	}
	for _, old := range paused {
		old.expectedExit.Store(true)
	}
	for j, i := range changes {
		r.httpWorkers[i] = groups[j]
	}
	for _, replacement := range ready {
		replacement.expectedExit.Store(false)
		// An exit racing with publication must still be reported.
		select {
		case <-replacement.done:
			r.workerError(fmt.Errorf("replacement native HTTP worker exited at commit"))
		default:
		}
	}
	r.routes = routes
	for _, old := range paused {
		if err := old.exchange('D', 'D'); err != nil {
			fmt.Fprintf(os.Stderr, "native HTTP worker drain failed: %v\n", err)
			old.stop()
		}
		old.control.Close()
	}
	return nil
}

func (w *nativeHTTPWorker) stop() {
	w.expectedExit.Store(true)
	if w.control != nil {
		w.control.Close()
	}
	select {
	case <-w.done:
		return
	default:
	}
	_ = syscall.Kill(-w.command.Process.Pid, syscall.SIGTERM)
	select {
	case <-w.done:
	case <-time.After(3 * time.Second):
		_ = syscall.Kill(-w.command.Process.Pid, syscall.SIGKILL)
		<-w.done
	}
}

func (r *nativeHTTPRuntime) Close() {
	r.close.Do(func() {
		r.closing.Store(true)
		for _, listeners := range r.listeners {
			for _, listener := range listeners {
				listener.Close()
			}
		}
		for _, worker := range r.workers {
			worker.stop()
		}
	})
}

func (r *nativeHTTPRuntime) Done() <-chan error { return r.done }

func prepareNativeHTTPResearch(data []byte, directory string) ([]byte, runtimeExtension, error) {
	executable, err := os.Executable()
	if err != nil {
		return nil, nil, err
	}
	binary := filepath.Join(filepath.Dir(executable), "native-http")
	tlsBinary := filepath.Join(filepath.Dir(executable), "native-http-tls")
	h2Binary := filepath.Join(filepath.Dir(executable), "native-http2")
	router := filepath.Join(filepath.Dir(executable), "native-router-front")
	residual := data
	var routes []nativeHTTPRoute
	var l4 []nativeL4Server
	var hasTLS, hasH2 bool
	for _, candidate := range []string{binary, tlsBinary, h2Binary, router} {
		st, statErr := os.Stat(candidate)
		if os.IsNotExist(statErr) {
			continue
		}
		if statErr != nil {
			return nil, nil, statErr
		}
		if !st.Mode().IsRegular() || st.Mode()&0111 == 0 {
			return nil, nil, fmt.Errorf("native research binary is not an executable regular file")
		}
		switch candidate {
		case binary:
			residual, routes, err = compileNativeHTTP(residual)
		case tlsBinary:
			hasTLS = true
		case h2Binary:
			hasH2 = true
		case router:
			residual, l4, err = compileNativeL4(residual, directory)
		}
		if err != nil {
			return nil, nil, err
		}
	}
	if (hasTLS || hasH2) && len(routes) == 0 {
		residual, routes, err = compileNativeHTTPS(residual, hasTLS, hasH2)
		if err != nil {
			return nil, nil, err
		}
	}
	if !hasTLS {
		tlsBinary = ""
	}
	if !hasH2 {
		h2Binary = ""
	}
	if len(routes) == 0 && len(l4) == 0 {
		if controllerOnly {
			return nil, nil, fmt.Errorf("controller requires a native data path")
		}
		return data, nil, nil
	}
	if controllerOnly {
		var eligible bool
		residual, eligible, err = controllerConfig(residual)
		if err != nil || !eligible {
			return nil, nil, fmt.Errorf("controller requires native applications")
		}
	}
	var l4Names []string
	for _, server := range l4 {
		l4Names = append(l4Names, server.name)
	}
	return residual, &nativeHTTPRuntime{binary: binary, tlsBinary: tlsBinary, h2Binary: h2Binary, router: router, directory: directory, routes: routes, l4: l4, savedL4: savedNativeServers(data, "layer4", l4Names), hash: sha256.Sum256(residual), done: make(chan error, 1)}, nil
}

func selectTerminalHTTP(data []byte) ([]byte, []nativeTerminalHTTPServer, error) {
	root, err := decode(data)
	if err != nil {
		return nil, nil, err
	}
	admin := object(root["admin"])
	if admin["disabled"] != true || !keysOnly(admin, "disabled") {
		return data, nil, nil
	}
	residual, routes, err := compileNativeHTTP(data)
	if err != nil || len(routes) == 0 || len(routes) > maxTerminalHTTPServers {
		return data, nil, err
	}
	root, err = decode(residual)
	if err != nil {
		return nil, nil, err
	}
	apps := object(root["apps"])
	http := object(apps["http"])
	if len(object(http["servers"])) != 0 {
		return data, nil, nil
	}
	delete(apps, "http")
	residual, err = json.Marshal(root)
	if err != nil {
		return nil, nil, err
	}
	servers := make([]nativeTerminalHTTPServer, 0, len(routes))
	for _, route := range routes {
		servers = append(servers, nativeTerminalHTTPServer{
			network: route.network, listen: route.listen, upstream: route.upstream,
			port: route.port, body: route.body, contentType: route.bodyType,
		})
	}
	return residual, servers, nil
}

func init() {
	prepareRuntimeExtension = prepareNativeHTTPResearch
	terminalHTTP = selectTerminalHTTP
}

var controllerOnly bool

// controllerConfig projects a configuration whose application servers have
// already been claimed by the native workers. Other modules stay in full Caddy.
func controllerConfig(input []byte) ([]byte, bool, error) {
	root, err := decode(input)
	if err != nil || !keysOnly(root, "admin", "apps", "logging") {
		return nil, false, err
	}
	admin, ok := nativeOptionalObject(root["admin"])
	if !ok || !keysOnly(admin, "listen", "disabled", "enforce_origin", "origins", "config") {
		return nil, false, nil
	}
	adminConfig, ok := nativeOptionalObject(admin["config"])
	if !ok || !keysOnly(adminConfig, "persist") {
		return nil, false, nil
	}
	logging, ok := nativeOptionalObject(root["logging"])
	if !ok || !keysOnly(logging, "logs") {
		return nil, false, nil
	}
	logs, ok := nativeOptionalObject(logging["logs"])
	if !ok || !keysOnly(logs, "default") {
		return nil, false, nil
	}
	defaultLog, ok := nativeOptionalObject(logs["default"])
	if !ok || !keysOnly(defaultLog, "level") {
		return nil, false, nil
	}
	apps, ok := root["apps"].(map[string]any)
	if !ok || len(apps) == 0 {
		return nil, false, nil
	}
	for name, value := range apps {
		app := object(value)
		servers, valid := app["servers"].(map[string]any)
		if (name != "http" && name != "layer4") || len(app) != 1 || !valid || len(servers) != 0 {
			return nil, false, nil
		}
	}
	delete(root, "apps")
	output, err := json.Marshal(root)
	return output, err == nil, err
}
