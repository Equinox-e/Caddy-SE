//go:build linux && amd64 && se_ready && se_nonblocking && cgo

package l4proxy

import (
	"runtime"
	"syscall"
	"testing"

	"go.uber.org/zap"
	"golang.org/x/sys/unix"
)

func TestSEEventPolicy(t *testing.T) {
	// Only change the locked test thread. Its return is conditional on
	// restoring the test's initial policy.
	runtime.LockOSThread()
	policy := func() uintptr {
		n, _, e := syscall.RawSyscall(unix.SYS_SCHED_GETSCHEDULER, 0, 0, 0)
		if e != 0 {
			t.Fatal(e)
		}
		return n
	}
	if policy() != 0 {
		t.Fatal("normal class expected")
	}
	defer func() {
		if e := seSetRelayPolicy(0); e != nil {
			t.Error(e)
			return
		}
		runtime.UnlockOSThread()
	}()
	s := seRelayScheduling{}
	s.enter()
	if s.held || policy() != 0 {
		t.Fatal("changed without opt-in")
	}
	s.want = true
	for n := 0; n < 12; n++ {
		s.enter()
		s.enter()
		if s.failed || !s.held || policy() != unix.SCHED_BATCH {
			t.Fatal("no change")
		}
		s.leave(zap.NewNop())
		s.leave(zap.NewNop())
		if s.failed || s.held || policy() != 0 {
			t.Fatal("not restored")
		}
	}
}
func TestSEEventChoice(t *testing.T) {
	for arg, want := range map[string]bool{"": false, "1": true, "2": false, "3": true, "9": true, "13": false, "01": false, "on": false, "-1": false} {
		if seRelayTune(arg, "/a", "") != want {
			t.Fatal(arg)
		}
	}

	for _, mode := range []string{"5", "7", "13"} {
		for _, row := range []struct {
			name, match string
			want        bool
		}{
			{"/a", "/a", true}, {"/a", "/a1", false}, {"/a1", "/a", false}, {"/a", "", false},
			{"/a", "*", false}, {"/b", "/a", false}, {"", "", false}, {"a", "a", false},
			{"/", "/", false}, {"/x\x00", "/x\x00", false}, {"/a", "//a", false}, {"/x/y.sock", "/x/y.sock", true},
		} {
			if seRelayTune(mode, row.name, row.match) != row.want {
				t.Fatal(mode, row.name, row.match)
			}
		}
	}
	for _, mode := range []string{"", "0", "4", "6", "07", "-5", "8", "3 "} {
		if seRelayTune(mode, "/a", "/a") {
			t.Fatal(mode)
		}
	}
}
func TestSEEventRestoreInheritedBatch(t *testing.T) {
	runtime.LockOSThread()
	policy := func() uintptr {
		n, _, e := syscall.RawSyscall(unix.SYS_SCHED_GETSCHEDULER, 0, 0, 0)
		if e != 0 {
			t.Fatal(e)
		}
		return n
	}
	old := policy()
	if old != 0 {
		t.Fatal("normal class expected")
	}
	defer func() {
		if e := seSetRelayPolicy(old); e != nil {
			t.Error(e)
			return
		}
		runtime.UnlockOSThread()
	}()
	none := seRelayScheduling{want: true, ordinary: true}
	none.enter()
	if !none.failed || none.held || policy() != old {
		t.Fatal("class mismatch should skip the override")
	}
	if err := seSetRelayPolicy(unix.SCHED_BATCH); err != nil {
		t.Fatal(err)
	}
	untouched := seRelayScheduling{ordinary: true}
	untouched.enter()
	if untouched.failed || untouched.held || policy() != unix.SCHED_BATCH {
		t.Fatal("override without path match")
	}
	s := seRelayScheduling{want: true, ordinary: true}
	for n := 0; n < 12; n++ {
		s.enter()
		s.enter()
		if s.failed || !s.held || s.original != unix.SCHED_BATCH || policy() != 0 {
			t.Fatal("expected ordinary class")
		}
		s.leave(zap.NewNop())
		s.leave(zap.NewNop())
		if s.failed || s.held || policy() != unix.SCHED_BATCH {
			t.Fatal("did not return to inherited policy")
		}
	}
}
