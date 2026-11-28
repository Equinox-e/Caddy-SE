//go:build linux

package l4proxy

import (
	"context"
	"errors"
	"fmt"
	"github.com/cilium/ebpf"
	"github.com/cilium/ebpf/asm"
	"github.com/cilium/ebpf/link"
	"golang.org/x/sys/unix"
	"io"
	"net"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Socket-map receive polling on the test kernel can miss a FIN wakeup when a
// Go read is already parked. On timeout inspect FIN state and unread bytes;
// never infer EOF from timeout alone. Redirected replies drain separately.
// This experimental adapter is only for the raw sockets opted into sockmap.
type kernelReplyReader struct {
	conn      net.Conn
	reader    io.Reader
	ctx       context.Context
	onRawRead func(int)
}

func (r kernelReplyReader) Read(p []byte) (int, error) {
	for {
		if r.ctx != nil {
			select {
			case <-r.ctx.Done():
				return 0, r.ctx.Err()
			default:
			}
		}
		if err := r.conn.SetReadDeadline(time.Now().Add(200 * time.Millisecond)); err != nil {
			return 0, err
		}
		n, err := r.reader.Read(p)
		timeout := false
		if e, ok := err.(net.Error); ok {
			timeout = e.Timeout()
		}
		if err != nil && n == 0 {
			tcp, ok := r.conn.(*net.TCPConn)
			if !ok {
				return 0, err
			}
			info, ie := replyTCPInfo(tcp)
			if ie != nil {
				return 0, ie
			}
			if info.State == 8 || info.State == 9 || info.State == 6 || (info.State == 7 && timeout) {
				raw, ie := tcp.SyscallConn()
				if ie != nil {
					return 0, ie
				}
				pending := 0
				outer := raw.Control(func(fd uintptr) { pending, ie = unix.IoctlGetInt(int(fd), unix.SIOCINQ) })
				if outer != nil {
					return 0, outer
				}
				if ie != nil {
					return 0, ie
				}
				if pending == 0 {
					return 0, io.EOF
				}
			}
			if strings.Contains(err.Error(), "not pollable") {
				raw, ie := tcp.SyscallConn()
				if ie != nil {
					return 0, ie
				}
				count := 0
				descriptor := -1
				outer := raw.Control(func(fd uintptr) { descriptor = int(fd); count, ie = unix.Read(descriptor, p) })
				if outer != nil {
					return 0, outer
				}
				if count > 0 {
					if r.onRawRead != nil {
						r.onRawRead(count)
					}
					return count, nil
				}
				if ie == nil {
					return 0, io.EOF
				}
				if ie != unix.EAGAIN && ie != unix.EINTR {
					return 0, ie
				}
				// Keep the socket owned by this reader while polling; caller cancellation
				// ends the reader before closing it. This feasibility adapter uses a
				// syscall wait, not Go's now-inapplicable runtime socket poll registration.
				events := []unix.PollFd{{Fd: int32(descriptor), Events: unix.POLLIN | unix.POLLRDHUP}}
				if _, ie = unix.Poll(events, 200); ie != nil && ie != unix.EINTR {
					return 0, ie
				}
				continue
			}
			if timeout {
				continue
			}
		}
		return n, err
	}
}

// Experimental, opt-in, client-first TCP reply redirection. Only sockets owned
// by this proxy are inserted. Client ingress stays on the ordinary Go path.
type kernelReplyEngine struct {
	sockets, ingress, peers, counters *ebpf.Map
	sequence                          *ebpf.Map
	initialSkip                       uint32
	parser, verdict                   *ebpf.Program
	mu                                sync.Mutex
	fin                               *finReactor
	active                            int
	closing                           bool
}

func newKernelReplyEngine() (_ *kernelReplyEngine, err error) {
	e := new(kernelReplyEngine)
	defer func() {
		if err != nil {
			e.destroy()
		}
	}()
	if inherited := os.Getenv("CADDY_REPLY_FDS"); inherited != "" {
		descriptors := strings.Split(inherited, ",")
		if len(descriptors) != 5 {
			return nil, errors.New("expected five inherited map descriptors")
		}
		targets := []**ebpf.Map{&e.sockets, &e.ingress, &e.peers, &e.counters, &e.sequence}
		for index, target := range targets {
			descriptor, de := strconv.Atoi(descriptors[index])
			if de != nil || descriptor < 3 {
				return nil, errors.New("invalid inherited map descriptor")
			}
			duplicate, de := unix.FcntlInt(uintptr(descriptor), unix.F_DUPFD_CLOEXEC, 0)
			if de != nil {
				return nil, de
			}
			imported, de := ebpf.NewMapFromFD(duplicate)
			if de != nil {
				unix.Close(duplicate)
				return nil, de
			}
			*target = imported
		}
		return e, nil
	}

	e.sockets, err = ebpf.NewMap(&ebpf.MapSpec{Name: "caddy_reply_s", Type: ebpf.SockHash, KeySize: 8, ValueSize: 4, MaxEntries: 65536})
	if err != nil {
		return nil, err
	}
	// The target map deliberately has no receive program. Attaching a verdict
	// to downstream sockets also changes their receive/FIN behavior, even PASS.
	e.ingress, err = ebpf.NewMap(&ebpf.MapSpec{Name: "caddy_reply_i", Type: ebpf.SockHash, KeySize: 8, ValueSize: 4, MaxEntries: 32768})
	if err != nil {
		return nil, err
	}
	e.peers, err = ebpf.NewMap(&ebpf.MapSpec{Name: "caddy_reply_p", Type: ebpf.Hash, KeySize: 8, ValueSize: 8, MaxEntries: 32768, Flags: unix.BPF_F_NO_PREALLOC})
	if err != nil {
		return nil, err
	}
	e.counters, err = ebpf.NewMap(&ebpf.MapSpec{Name: "caddy_reply_n", Type: ebpf.Hash, KeySize: 8, ValueSize: 8, MaxEntries: 32768, Flags: unix.BPF_F_NO_PREALLOC})
	if err != nil {
		return nil, err
	}
	e.sequence, err = ebpf.NewMap(&ebpf.MapSpec{Name: "caddy_seq_state", Type: ebpf.Hash, KeySize: 8, ValueSize: 24, MaxEntries: 32768, Flags: unix.BPF_F_NO_PREALLOC})
	if err != nil {
		return nil, err
	}
	e.verdict, err = ebpf.NewProgram(&ebpf.ProgramSpec{Name: "caddy_reply_tx", Type: ebpf.SkSKB, AttachType: ebpf.AttachSkSKBStreamVerdict, License: "GPL", Instructions: asm.Instructions{
		asm.Mov.Reg(asm.R6, asm.R1),
		asm.LoadMem(asm.R7, asm.R6, 0, asm.Word),
		asm.JEq.Imm(asm.R7, 0, "drop"),
		asm.FnGetSocketCookie.Call(),
		asm.StoreMem(asm.RFP, -8, asm.R0, asm.DWord),
		asm.LoadMapPtr(asm.R1, e.sequence.FD()), asm.Mov.Reg(asm.R2, asm.RFP), asm.Add.Imm(asm.R2, -8), asm.FnMapLookupElem.Call(), asm.JEq.Imm(asm.R0, 0, "drop"),
		asm.Mov.Reg(asm.R9, asm.R0), asm.LoadMem(asm.R7, asm.R9, 8, asm.Word), asm.JEq.Imm(asm.R7, 0, "drop"),

		asm.LoadMapPtr(asm.R1, e.peers.FD()), asm.Mov.Reg(asm.R2, asm.RFP), asm.Add.Imm(asm.R2, -8), asm.FnMapLookupElem.Call(),
		asm.JEq.Imm(asm.R0, 0, "pass"),
		asm.LoadMem(asm.R0, asm.R0, 0, asm.DWord), asm.StoreMem(asm.RFP, -16, asm.R0, asm.DWord),
		asm.Mov.Reg(asm.R1, asm.R6), asm.LoadMapPtr(asm.R2, e.sockets.FD()), asm.Mov.Reg(asm.R3, asm.RFP), asm.Add.Imm(asm.R3, -16), asm.Mov.Imm(asm.R4, 0), asm.FnSkRedirectHash.Call(),
		asm.JNE.Imm(asm.R0, 1, "exit"),
		asm.LoadMem(asm.R2, asm.R9, 12, asm.Word), asm.StoreMem(asm.R9, 0, asm.R2, asm.Word),
		asm.LoadMapPtr(asm.R1, e.counters.FD()), asm.Mov.Reg(asm.R2, asm.RFP), asm.Add.Imm(asm.R2, -8), asm.FnMapLookupElem.Call(),
		asm.JEq.Imm(asm.R0, 0, "pass"), asm.StoreXAdd(asm.R0, asm.R7, asm.DWord),
		asm.Mov.Imm(asm.R0, 1).WithSymbol("pass"), asm.Return().WithSymbol("exit"),
		asm.Mov.Imm(asm.R0, 0).WithSymbol("drop"), asm.Return(),
	}})
	if err != nil {
		return nil, fmt.Errorf("verdict: %w", err)
	}
	e.parser, err = ebpf.NewProgram(&ebpf.ProgramSpec{Name: "caddy_stream", Type: ebpf.SkSKB, AttachType: ebpf.AttachSkSKBStreamParser, License: "GPL", Instructions: asm.Instructions{
		asm.Mov.Reg(asm.R6, asm.R1), asm.LoadMem(asm.R7, asm.R6, 0, asm.Word), asm.LoadMem(asm.R8, asm.R6, 48, asm.Word),
		// Validate observed TCP cb sequence/end sequence relationship (allow FIN).
		asm.LoadMem(asm.R2, asm.R6, 52, asm.Word), asm.Sub.Reg32(asm.R2, asm.R8), asm.Sub.Reg32(asm.R2, asm.R7), asm.JGT.Imm(asm.R2, 1, "invalid"),
		asm.FnGetSocketCookie.Call(), asm.StoreMem(asm.RFP, -8, asm.R0, asm.DWord),
		asm.LoadMapPtr(asm.R1, e.sequence.FD()), asm.Mov.Reg(asm.R2, asm.RFP), asm.Add.Imm(asm.R2, -8), asm.FnMapLookupElem.Call(), asm.JEq.Imm(asm.R0, 0, "invalid"),
		asm.Mov.Reg(asm.R9, asm.R0), asm.LoadMem(asm.R2, asm.R9, 4, asm.Word), asm.JNE.Imm(asm.R2, 0, "initialized"),
		asm.LoadMem(asm.R2, asm.R9, 16, asm.Word), asm.Add.Reg32(asm.R2, asm.R8), asm.StoreMem(asm.R9, 0, asm.R2, asm.Word), asm.StoreImm(asm.R9, 4, 1, asm.Word),
		asm.LoadMem(asm.R2, asm.R9, 0, asm.Word).WithSymbol("initialized"), asm.Sub.Reg32(asm.R2, asm.R8), asm.JGE.Reg(asm.R2, asm.R7, "invalid"),
		asm.Mov.Reg32(asm.R3, asm.R8), asm.Add.Reg32(asm.R3, asm.R7), asm.StoreMem(asm.R9, 12, asm.R3, asm.Word),
		asm.Sub.Reg32(asm.R7, asm.R2), asm.StoreMem(asm.R9, 8, asm.R7, asm.Word), asm.Mov.Reg(asm.R0, asm.R7), asm.Return(),
		asm.Mov.Imm(asm.R0, -71).WithSymbol("invalid"), asm.Return(),
	}})
	if err != nil {
		return nil, err
	}
	for _, p := range []struct {
		p *ebpf.Program
		a ebpf.AttachType
	}{{e.parser, ebpf.AttachSkSKBStreamParser}, {e.verdict, ebpf.AttachSkSKBStreamVerdict}} {
		if err = link.RawAttachProgram(link.RawAttachProgramOptions{Target: e.ingress.FD(), Program: p.p, Attach: p.a}); err != nil {
			return nil, err
		}
	}
	return e, nil
}

func socketCookie(c *net.TCPConn) (cookie uint64, err error) {
	raw, err := c.SyscallConn()
	if err != nil {
		return 0, err
	}
	outer := raw.Control(func(fd uintptr) { cookie, err = unix.GetsockoptUint64(int(fd), unix.SOL_SOCKET, unix.SO_COOKIE) })
	if outer != nil {
		return 0, outer
	}
	return cookie, err
}

func replyTCPInfo(c *net.TCPConn) (info *unix.TCPInfo, err error) {
	raw, err := c.SyscallConn()
	if err != nil {
		return nil, err
	}
	outer := raw.Control(func(fd uintptr) { info, err = unix.GetsockoptTCPInfo(int(fd), unix.IPPROTO_TCP, unix.TCP_INFO) })
	if outer != nil {
		return nil, outer
	}
	return info, err
}

// An upstream FIN can reach its Go reader before the sockmap work queue has
// finished forwarding earlier payload. Sending the downstream FIN immediately
// would discard that queue under backpressure. Wait until the peer ACKs every
// payload byte before propagating FIN. Bytes_received includes the upstream FIN
// sequence byte, whereas Bytes_acked on an accepted downstream socket starts at
// zero. The pair precondition below excludes any earlier application traffic.
func (e *kernelReplyEngine) drainReply(down, up *net.TCPConn, contexts ...context.Context) error {
	ctx := context.Background()
	if len(contexts) > 0 {
		ctx = contexts[0]
	}
	u, err := replyTCPInfo(up)
	if err != nil {
		return err
	}
	const tcpClose = 7 // include/net/tcp_states.h
	if u.Bytes_received == 0 {
		return errors.New("kernel reply upstream did not reach clean FIN")
	}
	target := u.Bytes_received - 1
	delay := time.Millisecond
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		default:
		}
		d, err := replyTCPInfo(down)
		if err != nil {
			return err
		}
		if d.Bytes_acked >= target {
			return nil
		}
		if d.State == tcpClose {
			return errors.New("kernel reply downstream closed before drain")
		}
		time.Sleep(delay)
		if delay < 50*time.Millisecond {
			delay *= 2
		}
	}
}

func (e *kernelReplyEngine) addSocket(m *ebpf.Map, c *net.TCPConn, key uint64) error {
	raw, err := c.SyscallConn()
	if err != nil {
		return err
	}
	outer := raw.Control(func(fd uintptr) { value := uint32(fd); err = m.Update(key, value, ebpf.UpdateNoExist) })
	if outer != nil {
		return outer
	}
	return err
}

// Pair must run before the client's prefetched Hello is sent upstream. A TLS
// backend cannot produce a reply before that point, preventing queued-byte
// reordering. Server-first protocols are intentionally outside this contract.
func (e *kernelReplyEngine) pair(down, up *net.TCPConn) (release func() uint64, err error) {
	ui, err := replyTCPInfo(up)
	if err != nil {
		return nil, err
	}
	di, err := replyTCPInfo(down)
	if err != nil {
		return nil, err
	}
	if ui.State != 1 || di.State != 1 {
		return nil, errors.New("kernel reply requires established sockets; use ordinary copy")
	}
	if ui.Bytes_received != 0 || di.Bytes_sent != 0 || di.Bytes_acked != 0 {
		return nil, errors.New("kernel reply requires client-first sockets without earlier reply bytes")
	}
	e.mu.Lock()
	if e.closing {
		e.mu.Unlock()
		return nil, errors.New("kernel reply engine is closing")
	}
	e.active++
	e.mu.Unlock()
	dc, err := socketCookie(down)
	if err != nil {
		e.finished()
		return nil, err
	}
	uc, err := socketCookie(up)
	if err != nil {
		e.finished()
		return nil, err
	}
	cleanup := func() uint64 {
		// Stop new redirects before removing the target socket entry.
		_ = e.peers.Delete(uc)
		var n uint64
		_ = e.counters.Lookup(uc, &n)
		_ = e.ingress.Delete(uc)
		_ = e.sockets.Delete(dc)
		_ = e.counters.Delete(uc)
		e.finished()
		return n
	}
	var once sync.Once
	var counted uint64
	release = func() uint64 { once.Do(func() { counted = cleanup() }); return counted }
	if err = e.counters.Update(uc, uint64(0), ebpf.UpdateNoExist); err != nil {
		release()
		return nil, err
	}
	if err = e.peers.Update(uc, dc, ebpf.UpdateNoExist); err != nil {
		release()
		return nil, err
	}
	if err = e.addSocket(e.sockets, down, dc); err != nil {
		release()
		return nil, err
	}
	if err = e.addSocket(e.ingress, up, uc); err != nil {
		release()
		return nil, err
	}
	return release, nil
}

func (e *kernelReplyEngine) finished() {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.active--
	if e.closing && e.active == 0 {
		e.destroy()
	}
}
func (e *kernelReplyEngine) Close() {
	e.mu.Lock()
	defer e.mu.Unlock()
	e.closing = true
	if e.active == 0 {
		e.destroy()
	}
}
func (e *kernelReplyEngine) destroy() {
	if e.fin != nil {
		e.fin.close()
		e.fin = nil
	}
	if e.sequence != nil {
		e.sequence.Close()
		e.sequence = nil
	}
	if e.sockets != nil {
		e.sockets.Close()
		e.sockets = nil
	}
	if e.peers != nil {
		e.peers.Close()
		e.peers = nil
	}
	if e.counters != nil {
		e.counters.Close()
		e.counters = nil
	}
	if e.ingress != nil {
		e.ingress.Close()
		e.ingress = nil
	}
	if e.parser != nil {
		e.parser.Close()
		e.parser = nil
	}
	if e.verdict != nil {
		e.verdict.Close()
		e.verdict = nil
	}
}

func wake(c *net.TCPConn) error {
	raw, e := c.SyscallConn()
	if e != nil {
		return e
	}
	outer := raw.Control(func(fd uintptr) { e = unix.SetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_RCVLOWAT, 1) })
	if outer != nil {
		return outer
	}
	return e
}
func (e *kernelReplyEngine) bidirPair(d, u *net.TCPConn) (func(), error) {
	dc, err := socketCookie(d)
	if err != nil {
		return nil, err
	}
	uc, err := socketCookie(u)
	if err != nil {
		return nil, err
	}
	for _, c := range []*net.TCPConn{d, u} {
		info, err := replyTCPInfo(c)
		if err != nil {
			return nil, err
		}
		if info.State != 1 {
			return nil, fmt.Errorf("pair requires established sockets")
		}
	}
	e.mu.Lock()
	if e.closing {
		e.mu.Unlock()
		return nil, fmt.Errorf("engine closing")
	}
	e.active++
	e.mu.Unlock()
	var once sync.Once
	cleanup := func() {
		once.Do(func() {
			e.peers.Delete(dc)
			e.peers.Delete(uc)
			e.ingress.Delete(dc)
			e.ingress.Delete(uc)
			e.sockets.Delete(dc)
			e.sockets.Delete(uc)
			e.sequence.Delete(dc)
			e.sequence.Delete(uc)
			e.counters.Delete(dc)
			e.counters.Delete(uc)
			e.finished()
		})
	}
	for _, item := range []struct {
		c    *net.TCPConn
		k, p uint64
	}{{d, dc, uc}, {u, uc, dc}} {
		if err = e.sequence.Update(item.k, [6]uint32{}, ebpf.UpdateNoExist); err != nil {
			cleanup()
			return nil, err
		}
		if err = e.counters.Update(item.k, uint64(0), ebpf.UpdateNoExist); err != nil {
			cleanup()
			return nil, err
		}
		if err = e.peers.Update(item.k, item.p, ebpf.UpdateNoExist); err != nil {
			cleanup()
			return nil, err
		}
		if err = e.addSocket(e.sockets, item.c, item.k); err != nil {
			cleanup()
			return nil, err
		}
	}
	for _, item := range []struct {
		c *net.TCPConn
		k uint64
	}{{u, uc}, {d, dc}} {
		if err = e.addSocket(e.ingress, item.c, item.k); err != nil {
			cleanup()
			return nil, err
		}
	}
	if err = wake(u); err == nil {
		err = wake(d)
	}
	if err != nil {
		cleanup()
		return nil, err
	}
	return cleanup, nil
}
func (e *kernelReplyEngine) observeFIN(ctx context.Context, src, dst *net.TCPConn, ackedBase uint64) error {
	diagnostic := os.Getenv("CADDY_BIDIR_DIAG") == "1"
	nextTrace := time.Now()
	cookie, err := socketCookie(src)
	if err != nil {
		return err
	}
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		default:
		}
		info, err := replyTCPInfo(src)
		if err == nil && info.State != 8 && info.State != 9 && info.State != 6 && info.State != 7 {
			if err = e.waitFINEvent(ctx, src); err != nil {
				return err
			}
			continue
		}

		if diagnostic && time.Now().After(nextTrace) {
			dstInfo, _ := replyTCPInfo(dst)
			var forwarded uint64
			_ = e.counters.Lookup(cookie, &forwarded)
			fmt.Printf("bidir-observer cookie=%d src=%+v dst=%+v count=%d err=%v\n", cookie, info, dstInfo, forwarded, err)
			nextTrace = time.Now().Add(time.Second)
		}

		if err != nil {
			return err
		}
		// An active TCP socket can report CLOSE after it enters TIME_WAIT; require
		// the FIN sequence byte and exact redirected count rather than state alone.
		if info.State == 8 || info.State == 9 || info.State == 6 || info.State == 7 {
			raw, err := src.SyscallConn()
			if err != nil {
				return err
			}
			socketError := 0
			outer := raw.Control(func(fd uintptr) { socketError, err = unix.GetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_ERROR) })
			if outer != nil {
				return outer
			}
			if err != nil {
				return err
			}
			if socketError != 0 {
				return unix.Errno(socketError)
			}
			var forwarded uint64
			if err = e.counters.Lookup(cookie, &forwarded); err != nil {
				return err
			}
			if info.Bytes_received == 0 {
				return fmt.Errorf("closed socket without receive FIN bytes")
			}
			if info.State == 7 && forwarded >= info.Bytes_received {
				return fmt.Errorf("closed source without FIN sequence byte")
			}
			target := info.Bytes_received - 1
			if forwarded == target {
				to, err := replyTCPInfo(dst)
				if err != nil {
					return err
				}
				if to.Bytes_acked >= ackedBase+target {
					return dst.CloseWrite()
				}
				if to.State == 7 {
					return fmt.Errorf("destination closed before acknowledging redirected bytes")
				}

			}
		}
		time.Sleep(2 * time.Millisecond)
	}
}
