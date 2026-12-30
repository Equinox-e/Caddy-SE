//go:build linux && amd64

package monitor_test

import (
	"fmt"
	"runtime"
	"runtime/debug"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"
)

// No network. Force the sole P through blocking reads, many short timers,
// concurrent GC, queue transfers and GOMAXPROCS changes.
func TestSEMonitorStress(t *testing.T) {
	if runtime.NumCPU() != 1 || runtime.GOMAXPROCS(0) != 1 {
		t.Fatal("one assigned CPU required")
	}
	old := debug.SetGCPercent(32)
	defer debug.SetGCPercent(old)
	defer runtime.GOMAXPROCS(1)
	var received, fired atomic.Uint32
	var wg sync.WaitGroup
	const readers, n = 8, 160
	for i := 0; i < readers; i++ {
		f := [2]int{-1, -1}
		if e := syscall.Pipe2(f[:], syscall.O_CLOEXEC); e != nil {
			t.Fatal(e)
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			defer syscall.Close(f[0])
			defer syscall.Close(f[1])
			b := [1]byte{}
			for j := 0; j < n; j++ {
				val := byte(j)
				done := make(chan error, 1)
				write := func() {
					for {
						k, e := syscall.Write(f[1], []byte{val})
						if e == syscall.EINTR {
							continue
						}
						if e == nil && k != 1 {
							e = syscall.EIO
						}
						done <- e
						return
					}
				}
				if j%2 == 0 {
					go write()
				} else {
					time.AfterFunc(time.Duration((j%5)+1)*time.Microsecond, write)
				}
				for {
					k, e := syscall.Read(f[0], b[:])
					if e == syscall.EINTR {
						continue
					}
					if e != nil || k != 1 || b[0] != val {
						t.Error("pipe integrity")
						return
					}
					break
				}
				if e := <-done; e != nil {
					t.Error(e)
					return
				}
				received.Add(1)
			}
		}()
	}
	const wake = 1600
	wg.Add(wake)
	for j := 0; j < wake; j++ {
		time.AfterFunc(time.Duration(j%193)*time.Microsecond, func() {
			fired.Add(1)
			wg.Done()
		})
	}
	for j := 0; j < 20; j++ {
		runtime.GOMAXPROCS(1 + j%2)
		runtime.GC()
		time.Sleep(300 * time.Microsecond)
	}
	runtime.GOMAXPROCS(1)
	wg.Wait()
	if received.Load() != readers*n || fired.Load() != wake {
		t.Fatal("lost completion")
	}
	fmt.Println("STRESS", received.Load(), fired.Load())
}
