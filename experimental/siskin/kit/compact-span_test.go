package main

import (
	"fmt"
	"runtime"
	"runtime/debug"
	"sync"
	"testing"
)

type cell struct {
	back    *cell
	ordinal uint64
	payload [8176]byte
}

func TestSpanChurn(t *testing.T) {
	// At 8 KiB per object, this drives the same size class beyond both
	// the first 64 spans and its initial 1024-span index, repeatedly.
	debug.SetMemoryLimit(110 << 20)
	debug.SetGCPercent(32)
	for _, n := range []int{1, 2} {
		runtime.GOMAXPROCS(n)
		for _, slots := range []int{63, 64, 65, 1023, 1024, 1025, 4097, 4097, 4097} {
			const writers = 4
			var heads [writers]*cell
			var done sync.WaitGroup
			done.Add(writers)
			for w := 0; w < writers; w++ {
				go func(w int) {
					defer done.Done()
					var head *cell
					for i := w; i < slots; i += writers {
						p := &cell{back: head, ordinal: uint64(i)}
						p.payload[0] = byte(i)
						p.payload[len(p.payload)-1] = byte(i >> 8)
						head = p
						if i%127 == 0 {
							runtime.Gosched()
						}
					}
					heads[w] = head
				}(w)
			}
			runtime.GC()
			done.Wait()
			runtime.GC()
			visited := 0
			for w, head := range heads {
				i := slots - 1 - (slots-1-w)%writers
				for p := head; p != nil; p = p.back {
					if p.ordinal != uint64(i) || p.payload[0] != byte(i) || p.payload[len(p.payload)-1] != byte(i>>8) {
						t.Fatal("corrupt allocation", n, slots, w, i)
					}
					visited++
					i -= writers
				}
			}
			if visited != slots {
				t.Fatal("lost nodes", n, slots, visited)
			}
			debug.FreeOSMemory()
		}
		var stats runtime.MemStats
		runtime.ReadMemStats(&stats)
		fmt.Println("workers", n, "GC cycles", stats.NumGC, "heap sys", stats.HeapSys, "gc sys", stats.GCSys)
	}
}
