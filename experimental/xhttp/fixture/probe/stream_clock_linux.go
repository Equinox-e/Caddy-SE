package main

import (
	"syscall"
	"unsafe"
)

const streamClockMonotonic = true

// The origin and driver share this clock when run on the same Linux host and
// in the same time namespace. Go's time.Time does not expose its monotonic
// timestamp across processes.
func streamTick() (int64, error) {
	const clockMonotonic = 1
	var stamp syscall.Timespec
	_, _, errno := syscall.RawSyscall(syscall.SYS_CLOCK_GETTIME, clockMonotonic, uintptr(unsafe.Pointer(&stamp)), 0)
	if errno != 0 {
		return 0, errno
	}
	return stamp.Nano(), nil
}
