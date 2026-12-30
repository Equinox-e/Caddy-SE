package caddycmd

import (
	"fmt"
	"os"
	"runtime"
	"runtime/debug"
	"time"
)

// Optional one-time release after cmdRun has dropped references to the
// startup buffers. Never runs as a reload callback or on a request path.
func seAfterBoot() {
	mode := os.Getenv("CADDY_SE_EXPERIMENT_BOOT_RELEASE")
	diagnose := os.Getenv("CADDY_SE_EXPERIMENT_GO_ROOM") == "1"
	if !diagnose && mode != "1" && mode != "2" && mode != "3" {
		return
	}
	start := time.Now()
	if diagnose {
		seRoom(0, start)
	}
	switch mode {
	case "1":
		runtime.GC()
	case "2":
		debug.FreeOSMemory()
	case "3":
		runtime.GC()
		debug.FreeOSMemory()
	}
	if diagnose {
		seRoom(1, start)
		go func() {
			for i, sec := range []int{1, 4, 8, 15, 20, 26, 32, 36, 39, 45, 51} {
				time.Sleep(time.Until(start.Add(time.Duration(sec) * time.Second)))
				seRoom(2+i, start)
			}
		}()
	}
}

// Opt-in lab diagnostic only. No configuration, network data, addresses,
// or identifiers. Runs in a separate experiment outside the scored pairs.
func seRoom(i int, start time.Time) {
	var m runtime.MemStats
	runtime.ReadMemStats(&m)
	fmt.Fprintf(os.Stderr, "SE room %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d %d\n",
		i, time.Since(start).Microseconds(), m.Sys, m.HeapSys, m.HeapAlloc, m.HeapIdle,
		m.HeapInuse, m.HeapReleased, m.HeapObjects, m.StackInuse, m.StackSys,
		m.MSpanInuse, m.MCacheInuse, m.GCSys, m.OtherSys, m.NextGC,
		m.NumGC, m.PauseTotalNs, m.Mallocs, m.TotalAlloc, runtime.NumGoroutine())
}
