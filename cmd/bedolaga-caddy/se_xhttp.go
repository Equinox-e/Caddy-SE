//go:build linux && cgo && se_xhttp

package main

/*
#cgo LDFLAGS: -L${SRCDIR} -lse_xhttp -ldl -lpthread -lm
#include <stdlib.h>
typedef struct Engine Engine;
extern Engine *se_start(const char *const *values);
extern int se_submit(Engine *, int, const unsigned char *, size_t);
extern void se_drain(Engine *);
static Engine *start_engine(const char *grpc, const char *xhttp, const char *fallback, const char *prefix, const char *path, const char *cert, const char *key) {
    const char *values[] = { grpc, xhttp, fallback, prefix, path, cert, key };
    return se_start(values);
}
*/
import "C"

import (
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/mholt/caddy-l4/layer4"
	"net"
	"net/netip"
	"os"
	"path/filepath"
	"strings"
	"sync"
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
	caddy.RegisterModule(new(NativeTLS))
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
	if a.Listen == "" {
		return errors.New("missing se_xhttp listener")
	}
	return a.validateRoutes()
}
func (a *XHTTPApp) validateRoutes() error {
	values := []string{a.GRPC, a.XHTTP, a.Fallback}
	if a.Listen != "" {
		values = append(values, a.Listen)
	}
	for _, v := range values {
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

func (a *XHTTPApp) startEngine(cert, key string) *C.Engine {
	strs := []string{a.GRPC, a.XHTTP, a.Fallback, a.GRPCPrefix, a.XHTTPPath, cert, key}
	var v [7]*C.char
	for i, s := range strs {
		v[i] = C.CString(s)
		defer C.free(unsafe.Pointer(v[i]))
	}
	return C.start_engine(v[0], v[1], v[2], v[3], v[4], v[5], v[6])
}
func (a *XHTTPApp) Start() error {
	addr, err := caddy.ParseNetworkAddress("tcp4/" + a.Listen)
	if err != nil {
		return err
	}
	engine := a.startEngine("", "")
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
		if code := C.se_submit(engine, C.int(fd), nil, 0); code != 0 {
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

// NativeTLS is a terminal L4 handler for explicit certificate HTTP/2 routes.
// It never replaces caddytls policies on managed or client-authenticated sites.
type NativeTLS struct {
	Certificate string `json:"certificate"`
	Key         string `json:"key"`
	GRPC        string `json:"grpc"`
	XHTTP       string `json:"xhttp"`
	Fallback    string `json:"fallback"`
	GRPCPrefix  string `json:"grpc_prefix"`
	XHTTPPath   string `json:"xhttp_path"`
	mu          sync.RWMutex
	engine      *C.Engine
}

func (*NativeTLS) CaddyModule() caddy.ModuleInfo {
	return caddy.ModuleInfo{ID: "layer4.handlers.se_tls", New: func() caddy.Module { return new(NativeTLS) }}
}
func (h *NativeTLS) Provision(ctx caddy.Context) error {
	if !filepath.IsAbs(h.Certificate) || !filepath.IsAbs(h.Key) || strings.ContainsAny(h.Certificate+h.Key, "\x00") {
		return errors.New("certificate and key must be absolute PEM paths")
	}
	a := XHTTPApp{GRPC: h.GRPC, XHTTP: h.XHTTP, Fallback: h.Fallback, GRPCPrefix: h.GRPCPrefix, XHTTPPath: h.XHTTPPath}
	if err := a.validateRoutes(); err != nil {
		return err
	}
	h.engine = a.startEngine(h.Certificate, h.Key)
	if h.engine == nil {
		return errors.New("could not initialize HTTP/2 TLS engine")
	}
	return nil
}
func (h *NativeTLS) Handle(cx *layer4.Connection, _ layer4.Handler) error {
	// Matchers may already have read the first TLS records. Preserve those
	// bytes and consume any corresponding MSG_PEEK data exactly once.
	if _, ok := cx.Conn.(*net.TCPConn); !ok {
		return errors.New("se_tls requires a raw TCP connection")
	}
	if err := cx.FinishKernelPeek(); err != nil {
		return err
	}
	prefix := cx.MatchingBytes()
	if len(prefix) > 65536 {
		return errors.New("oversized L4 prefix")
	}
	var ptr *C.uchar
	if len(prefix) > 0 {
		ptr = (*C.uchar)(unsafe.Pointer(&prefix[0]))
	}
	h.mu.RLock()
	defer h.mu.RUnlock()
	if h.engine == nil {
		return net.ErrClosed
	}
	fd, err := duplicate(cx.Conn)
	if err != nil {
		return err
	}
	if code := C.se_submit(h.engine, C.int(fd), ptr, C.size_t(len(prefix))); code != 0 {
		return fmt.Errorf("se_tls admission error %d", int(code))
	}
	return nil
}
func (h *NativeTLS) Cleanup() error {
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.engine != nil {
		C.se_drain(h.engine)
		h.engine = nil
	}
	return nil
}

var _ layer4.NextHandler = (*NativeTLS)(nil)
var _ caddy.CleanerUpper = (*NativeTLS)(nil)

// UnmarshalCaddyfile implements the opt-in se_tls block inside layer4.
func (h *NativeTLS) UnmarshalCaddyfile(d *caddyfile.Dispenser) error {
	d.Next()
	if d.CountRemainingArgs() != 0 {
		return d.ArgErr()
	}
	fields := map[string]*string{"certificate": &h.Certificate, "key": &h.Key, "grpc": &h.GRPC, "xhttp": &h.XHTTP, "fallback": &h.Fallback, "grpc_prefix": &h.GRPCPrefix, "xhttp_path": &h.XHTTPPath}
	for depth := d.Nesting(); d.NextBlock(depth); {
		key := d.Val()
		field, ok := fields[key]
		if !ok {
			return d.Errf("unrecognized or duplicate se_tls option %s", key)
		}
		if !d.AllArgs(field) || d.NextBlock(depth+1) {
			return d.ArgErr()
		}
		delete(fields, key)
	}
	if len(fields) != 0 {
		return d.Err("se_tls requires certificate, key, grpc, xhttp, fallback, grpc_prefix and xhttp_path")
	}
	return nil
}

var _ caddyfile.Unmarshaler = (*NativeTLS)(nil)
