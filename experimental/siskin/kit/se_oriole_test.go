//go:build linux && amd64 && se_ready && se_nonblocking && cgo

package l4proxy

import (
	"bytes"
	"io"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

func TestSEAdjacentModes(t *testing.T) {
	for mode, want := range map[string]int{"": 35, "1": 1, "35": 35, "60": 60, "0": 0, "9": 0, "100": 0, "-1": 0, "60x": 0} {
		if seAdjacentBudget(mode, true) != want || seAdjacentBudget(mode, false) != 0 {
			t.Fatal(mode)
		}
	}
}

func TestSEAdjacentTraining(t *testing.T) {
	const armed uint32 = 1 << 31
	for _, start := range []uint32{0, 2337, armed - 2, ^uint32(0) - 15} {
		history, on := seAdjacentStep(0, 7003, true, start)
		if on || history&armed != 0 {
			t.Fatal("first piece")
		}
		history, on = seAdjacentStep(history, 7011, true, start+37)
		if on || history&armed == 0 {
			t.Fatal("training")
		}
		history, on = seAdjacentStep(history, 11999, true, start+1100)
		if !on {
			t.Fatal("next burst")
		}
		history, on = seAdjacentStep(history, 5011, true, start+1120)
		if on {
			t.Fatal("two probes in one burst")
		}
		history, on = seAdjacentStep(history, 7003, false, start+8300)
		if on {
			t.Fatal("busy ready list")
		}
		history, on = seAdjacentStep(history, 171, true, start+20000)
		if on {
			t.Fatal("short message")
		}
		history, on = seAdjacentStep(history, 12288, true, start+24000)
		if on || history != 0 {
			t.Fatal("large reset")
		}
		history, on = seAdjacentStep(history, 7003, true, start+38000)
		if on {
			t.Fatal("unexpected")
		}
		history, on = seAdjacentStep(history, 7099, true, start+39001)
		if on || history&armed != 0 {
			t.Fatal("distant pieces")
		}
	}
}

func TestSEAdjacentDeferredClose(t *testing.T) {
	for _, code := range []int32{-1, int32(unix.ECONNRESET)} {
		func() {
			a, e := unix.Socketpair(unix.AF_UNIX, unix.SOCK_STREAM|unix.SOCK_NONBLOCK|unix.SOCK_CLOEXEC, 0)
			if e != nil {
				t.Fatal(e)
			}
			defer unix.Close(a[0])
			defer unix.Close(a[1])
			ep, e := unix.EpollCreate1(unix.EPOLL_CLOEXEC)
			if e != nil {
				t.Fatal(e)
			}
			defer unix.Close(ep)
			prefix := seReplyBody(447, 43)
			f := seFlow{id: 8, down: -1, up: a[0], afterInput: code}
			f.pending[0] = prefix
			// No read may resume before the tail drains.
			if e = f.sync(ep, f.down); e != nil {
				t.Fatal(e)
			}
			if f.interests != [2]uint32{0, unix.EPOLLIN | unix.EPOLLOUT} {
				t.Fatal("premature")
			}
			more, e := f.step(ep, f.down, 1, unix.EPOLLOUT, make([]byte, 8192), nil)
			if e != nil || !more || f.eof != [2]bool{true, false} || f.pending[0] != nil || f.afterInput != 0 {
				t.Fatal("state", e)
			}
			buf := make([]byte, 700)
			if n, e := unix.Read(a[1], buf); n != len(prefix) || e != nil || !bytes.Equal(prefix, buf[:n]) {
				t.Fatal("tail", n, e)
			}
			if n, e := unix.Read(a[1], buf); n != 0 || e != nil {
				t.Fatal("eof", n, e)
			}
			if n, e := unix.Write(a[1], prefix); n != len(prefix) || e != nil {
				t.Fatal("reverse", n, e)
			}
		}()
	}
}

func TestSEAdjacentPieces(t *testing.T) {
	seSingleCore(t)
	for _, mode := range []string{"1", "35", "60"} {
		t.Setenv("CADDY_SE_EXPERIMENT_ADJACENT_US", mode)
		a, b := sePairFixture(t)
		x, u := a.open(t)
		y, v := b.open(t)
		defer x.Close()
		defer y.Close()
		defer u.Close()
		defer v.Close()
		chunk := make([]byte, 12544)
		for i := 0; i < 6; i++ {
			p := seReplyBody(len(chunk), byte(i))
			for _, p1 := range [][]byte{p[:5071], p[5071:]} {
				if n, e := x.Write(p1); e != nil || n != len(p1) {
					t.Fatal(n, e)
				}
			}
			if _, e := io.ReadFull(u, chunk); e != nil || !bytes.Equal(p, chunk) {
				t.Fatal("pieces", e)
			}
			time.Sleep(2 * time.Millisecond)
		}
		goBack := seReplyBody(303319, 26)
		rx := seReplyTrain(u, goBack)
		sePairExchange(t, y, v, 185)
		te := seReplyBody(8109, 9)
		seReplyVerify(t, u, te, seReplyTrain(x, te))
		seReplyVerify(t, x, goBack, rx)
		b.batch.drain()
		a.batch.drain()
		seWait(t, a.batch, a.target)
	}
}

func TestSEPolicyModes(t *testing.T) {
	for s, k := range map[string]int{"": 0, "0": 0, "1": 1, "2": 2, "3": 3, "4": 4, "6": 6, "14": 14, "5": 0, "11": 0, "-1": 0, "booster": 0} {
		if seAdjacentPolicy(s, true) != k || seAdjacentPolicy(s, false) != 0 {
			t.Fatal(s)
		}
	}
}

func TestSEPolicyFirst(t *testing.T) {
	const start uint32 = 1 << 30
	for _, policy := range []int{0, 1, 2, 3} {
		state, on := sePolicyStep(start, 4095, true, 2396, policy)
		if on || state != start {
			t.Fatal("short prefix", policy)
		}
		state, on = sePolicyStep(state, 4096, true, 4004, policy)
		if on != (policy&1 != 0) || state != 4004 {
			t.Fatal("initial opportunity", policy, on, state)
		}
		state, on = sePolicyStep(state, 4096, true, 9000, policy)
		if on {
			t.Fatal("unconfirmed second", policy)
		}
		state, on = sePolicyStep(start, 9971, false, 4015, policy)
		if on || state != 4015 {
			t.Fatal("busy", policy)
		}
		state, on = sePolicyStep(start, 13333, true, 4035, policy)
		if on || state != 0 {
			t.Fatal("not a prefix", policy)
		}
	}
}

func TestSEPolicyContinuation(t *testing.T) {
	// All longer-burst modes retain the conservative default for the
	// first pair. A busy ready list never waits for a larger input.
	for _, mode := range []int{4, 6, 14} {
		const active uint32 = 1 << 31
		for _, at := range []uint32{164, 1<<30 - 1, 1<<30 - 50, ^uint32(0) - 15} {
			for _, input := range []int{4096, 8154, 12287, 12288, 16600, 20479, 20480, 33042} {
				entry, ready := sePolicyStep(0, 7600, true, at, mode)
				if ready || entry == 0 || entry&active != 0 {
					t.Fatal("untrained", mode, entry)
				}
				next, ready := sePolicyStep(entry, input, true, at+51, mode)
				armed := input < 12288 || mode&2 != 0
				if ready || (next&active != 0) != armed {
					t.Fatal("first pair", mode, input, next)
				}
				_, ready = sePolicyStep(next, input, true, at+191, mode)
				expect := armed && (input < 12288 || mode&8 != 0 && input < 20480)
				if ready != expect {
					t.Fatal("follow-up", mode, input, at, ready)
				}
				_, ready = sePolicyStep(next, input, false, at+231, mode)
				if ready {
					t.Fatal("other connections pending")
				}
				if state, yes := sePolicyStep(next, 17011, true, at+2051, mode); yes || state != 0 {
					t.Fatal("timeout", mode)
				}
				if _, yes := sePolicyStep(next, 3999, true, at+501, mode); yes {
					t.Fatal("short")
				}
				if _, yes := sePolicyStep(next&^active, 7600, true, at+346, mode); yes {
					t.Fatal("not disarmed", mode)
				}
				h, _ := sePolicyStep(next, 22211, true, at+252, mode)
				if _, yes := sePolicyStep(h, 7744, true, at+351, mode); yes != armed {
					t.Fatal("retained", mode, input, at, h)
				}
			}
		}
	}
	const start uint32 = 1 << 30
	const armed uint32 = 1 << 31
	for _, policy := range []int{0, 1, 2, 3} {
		for _, n := range []int{12288, 16384, 16390, 21603, 32768, 65536} {
			for _, gap := range []uint32{20, 1000, 1001, 1405} {
				state, on := sePolicyStep(0, 8012, true, start-19, policy)
				if on || state == 0 {
					t.Fatal("begin")
				}
				state, on = sePolicyStep(state, n, true, start-19+gap, policy)
				can := gap <= 1000 && policy&2 != 0
				if on || (state == armed) != can {
					t.Fatal("continuation", gap, n, policy)
				}
				state, on = sePolicyStep(state, 8192, true, start+4500, policy)
				if on != can {
					t.Fatal("ready", gap, n, policy)
				}
				_, on = sePolicyStep(state, 7999, true, start+4501, policy)
				if on {
					t.Fatal("duplicate probe", gap, n, policy)
				}
			}
		}
	}
}

func TestSEPolicySessions(t *testing.T) {
	seSingleCore(t)
	for _, p := range []string{"1", "2", "3", "4", "6", "14"} {
		t.Setenv("CADDY_SE_EXPERIMENT_UPLOAD_HINT", p)
		t.Setenv("CADDY_SE_EXPERIMENT_ADJACENT_US", "35")
		for _, n := range []int{7331, 5191, 11855, 9637} {
			func() {
				a, b := sePairFixture(t)
				x, u := a.open(t)
				y, v := b.open(t)
				defer x.Close()
				defer u.Close()
				defer y.Close()
				defer v.Close()
				data := seReplyBody(49310, 13)
				if e := x.SetWriteDeadline(time.Now().Add(4 * time.Second)); e != nil {
					t.Fatal(e)
				}
				if k, e := x.Write(data[:n]); k != n || e != nil {
					t.Fatal("write", e, k)
				}
				sePairExchange(t, y, v, 193)
				seReplyVerify(t, u, data, seReplyTrain(x, data[n:]))
				back := seReplyBody(25771, byte(n))
				seReplyVerify(t, x, back, seReplyTrain(u, back))
				b.batch.drain()
				a.batch.drain()
				seWait(t, a.batch, a.target)
			}()
		}
	}
}
