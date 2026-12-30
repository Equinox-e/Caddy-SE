//go:build linux && amd64

package monitor_test

import (
	"fmt"
	"os"
	"runtime"
	"runtime/debug"
	"sort"
	"syscall"
	"testing"
	"time"
)

// Verify timer and syscall handoff liveness on an isolated single-CPU process.
// This intentionally forces a Go thread to wait in a kernel read. No sockets,
// users or production services participate.
func TestSEMonitor(t *testing.T) {
	if runtime.NumCPU() != 1 || runtime.GOMAXPROCS(0) != 1 {
		t.Fatalf("want exactly 1 CPU, got %d/%d", runtime.NumCPU(), runtime.GOMAXPROCS(0))
	}
	old := debug.SetGCPercent(32)
	defer debug.SetGCPercent(old)
	var pipes [2]int
	if err := syscall.Pipe2(pipes[:], syscall.O_CLOEXEC); err != nil {
		t.Fatal(err)
	}
	defer syscall.Close(pipes[0])
	defer syscall.Close(pipes[1])
	for _, mode := range []string{"runnable", "busy", "timer", "idle"} {
		t.Run(mode, func(t *testing.T) {
			var elapsed []int64
			var io [1]byte
			write := []byte{47}
			for i := 0; i < 320; i++ {
				if mode == "busy" {
					until := time.Now().Add((150 + time.Duration(i%8)*47) * time.Microsecond)
					for time.Now().Before(until) {
					}
				}
				t0 := time.Now()
				var fired = time.Microsecond * 200
				if mode == "idle" {
					time.Sleep(fired)
				} else {
					done := make(chan error, 1)
					send := func() {
						for {
							n, e := syscall.Write(pipes[1], write)
							if e == syscall.EINTR {
								continue
							}
							if n != 1 && e == nil {
								e = syscall.EIO
							}
							done <- e
							return
						}
					}
					if mode == "runnable" || mode == "busy" {
						fired = 0
						go send()
					} else {
						time.AfterFunc(fired, send)
					}
					for {
						n, e := syscall.Read(pipes[0], io[:])
						if e == syscall.EINTR {
							continue
						}
						if e != nil || n != 1 || io[0] != 47 {
							t.Fatal("pipe read", n, e)
						}
						break
					}
					if e := <-done; e != nil {
						t.Fatal(e)
					}
				}
				diff := time.Since(t0) - fired
				if diff < 0 {
					t.Fatal("timer fired early")
				}
				if i >= 20 {
					elapsed = append(elapsed, diff.Microseconds())
				}
			}
			sort.Slice(elapsed, func(i, j int) bool { return elapsed[i] < elapsed[j] })
			fmt.Printf("TESTMON %s %d %d %d %d %d %d\n", os.Args[0], len(elapsed), elapsed[149], elapsed[269], elapsed[296], elapsed[299], runtime.NumGoroutine())
		})
	}
}
