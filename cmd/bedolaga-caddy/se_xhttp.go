//go:build linux && cgo && se_xhttp

package main

/*
#cgo LDFLAGS: -L${SRCDIR} -lse_xhttp -ldl -lpthread -lm
#include <stdlib.h>
typedef struct Engine Engine;
extern Engine *se_start(const char *const *values);
extern int se_submit(Engine *, int);
extern void se_drain(Engine *);
static Engine *start_engine(const char *grpc, const char *xhttp, const char *fallback, const char *prefix, const char *path) {
    const char *values[] = { grpc, xhttp, fallback, prefix, path };
    return se_start(values);
}
*/
import "C"

import (
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"os"
	"strings"
	"syscall"
	"time"
	"unsafe"

	"github.com/caddyserver/caddy/v2"
	"github.com/caddyserver/caddy/v2/caddyconfig/caddyfile"
	"github.com/caddyserver/caddy/v2/caddyconfig/httpcaddyfile"
	"go.uber.org/zap"
	"golang.org/x/sys/unix"
)

//go:embed router.env
var routerDefaults string

func init() {
	for _, line := range strings.Fields(routerDefaults) {
		key, value, ok := strings.Cut(line, "=")
		if !ok || !strings.HasPrefix(key, "CADDY_SE_EXPERIMENT_") {
			panic("invalid router defaults")
		}
		if _, set := os.LookupEnv(key); !set {
			if err := os.Setenv(key, value); err != nil {
				panic(err)
			}
		}
	}
	caddy.RegisterModule(XHTTPApp{})
	httpcaddyfile.RegisterGlobalOption("se_xhttp", parseXHTTP)
}

type XHTTPApp struct {
	Listen     string `json:"listen"`
	GRPC       string `json:"grpc"`
	XHTTP      string `json:"xhttp"`
	Fallback   string `json:"fallback"`
	GRPCPrefix string `json:"grpc_prefix"`
	XHTTPPath  string `json:"xhttp_path"`
	ctx        caddy.Context
	listener   net.Listener
	done       chan struct{}
}

func (XHTTPApp) CaddyModule() caddy.ModuleInfo {
	return caddy.ModuleInfo{ID: "se_xhttp", New: func() caddy.Module { return new(XHTTPApp) }}
}
func (a *XHTTPApp) Provision(ctx caddy.Context) error { a.ctx = ctx; return nil }
func (a *XHTTPApp) Validate() error {
	for _, v := range []string{a.Listen, a.GRPC, a.XHTTP, a.Fallback} {
		p, e := netip.ParseAddrPort(v)
		if e != nil || !p.Addr().Is4() || !p.Addr().IsLoopback() || p.Port() == 0 || p.String() != v {
			return fmt.Errorf("expected canonical IPv4 loopback endpoint, got %q", v)
		}
	}
	if a.Listen == a.GRPC || a.Listen == a.XHTTP || a.Listen == a.Fallback {
		return errors.New("recursive se_xhttp route")
	}
	for _, v := range []string{a.GRPCPrefix, a.XHTTPPath} {
		if len(v) < 2 || v[0] != '/' || strings.ContainsAny(v, "?#%*\\\x00\r\n\t ") || strings.Contains(v, "//") || strings.Contains(v, "/../") || strings.Contains(v, "/./") || strings.HasSuffix(v, "/.") || strings.HasSuffix(v, "/..") {
			return fmt.Errorf("invalid route %q", v)
		}
	}
	g := strings.ToLower(strings.TrimSuffix(a.GRPCPrefix, "/"))
	x := strings.ToLower(a.XHTTPPath)
	if g == x || strings.HasPrefix(x, g+"/") || strings.HasPrefix(g, x+"/") || strings.HasSuffix(x, "/") {
		return errors.New("ambiguous se_xhttp routes")
	}
	return nil
}
func parseXHTTP(d *caddyfile.Dispenser, previous any) (any, error) {
	if previous != nil {
		return nil, d.Err("duplicate se_xhttp")
	}
	var a XHTTPApp
	opts := map[string]*string{"grpc": &a.GRPC, "xhttp": &a.XHTTP, "fallback": &a.Fallback, "grpc_prefix": &a.GRPCPrefix, "xhttp_path": &a.XHTTPPath}
	d.Next()
	if !d.AllArgs(&a.Listen) {
		return nil, d.ArgErr()
	}
	for depth := d.Nesting(); d.NextBlock(depth); {
		k := d.Val()
		dst, ok := opts[k]
		if !ok {
			return nil, d.Errf("unknown or repeated se_xhttp option %s", k)
		}
		delete(opts, k)
		if !d.AllArgs(dst) {
			return nil, d.ArgErr()
		}
	}
	if err := a.Validate(); err != nil {
		return nil, err
	}
	raw, err := json.Marshal(a)
	return httpcaddyfile.App{Name: "se_xhttp", Value: raw}, err
}

func (a *XHTTPApp) Start() error {
	addr, err := caddy.ParseNetworkAddress("tcp4/" + a.Listen)
	if err != nil {
		return err
	}
	strs := []string{a.GRPC, a.XHTTP, a.Fallback, a.GRPCPrefix, a.XHTTPPath}
	var v [5]*C.char
	for i, s := range strs {
		v[i] = C.CString(s)
		defer C.free(unsafe.Pointer(v[i]))
	}
	engine := C.start_engine(v[0], v[1], v[2], v[3], v[4])
	if engine == nil {
		return errors.New("embedded XHTTP startup failed")
	}
	ln, err := addr.Listen(a.ctx, 0, net.ListenConfig{})
	if err != nil {
		C.se_drain(engine)
		return err
	}
	a.listener = ln.(net.Listener)
	a.done = make(chan struct{})
	go a.accept(engine)
	return nil
}

func (a *XHTTPApp) accept(engine *C.Engine) {
	defer close(a.done)
	defer C.se_drain(engine)
	log := a.ctx.Logger()
	for {
		conn, err := a.listener.Accept()
		if errors.Is(err, net.ErrClosed) {
			return
		}
		if err != nil {
			log.Error("se_xhttp accept", zap.Error(err))
			time.Sleep(100 * time.Millisecond)
			continue
		}
		fd, err := duplicate(conn)
		conn.Close()
		if err != nil {
			log.Error("se_xhttp duplicate", zap.Error(err))
			continue
		}
		// se_submit consumes fd on all return paths.
		if code := C.se_submit(engine, C.int(fd)); code != 0 {
			log.Error("se_xhttp admission", zap.Int("code", int(code)))
		}
	}
}
func duplicate(conn net.Conn) (int, error) {
	sc, ok := conn.(syscall.Conn)
	if !ok {
		return -1, errors.New("expected raw TCP connection")
	}
	raw, err := sc.SyscallConn()
	if err != nil {
		return -1, err
	}
	var dup int
	var e error
	if err := raw.Control(func(fd uintptr) { dup, e = unix.FcntlInt(fd, unix.F_DUPFD_CLOEXEC, 0) }); err != nil {
		return -1, err
	}
	return dup, e
}
func (a *XHTTPApp) Stop() error {
	if a.listener == nil {
		return nil
	}
	err := a.listener.Close()
	<-a.done
	return err
}

var _ caddy.App = (*XHTTPApp)(nil)
var _ caddy.Provisioner = (*XHTTPApp)(nil)
var _ caddy.Validator = (*XHTTPApp)(nil)
