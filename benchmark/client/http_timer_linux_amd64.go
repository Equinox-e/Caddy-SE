//go:build linux && amd64

package main

import (
	"fmt"
	"io"
	"os"
	"syscall"
	"time"
	"unsafe"
)

func init() {
	openRequestDeadlineTimer = func() (requestDeadlineTimer, error) { return newHTTPRequestTimer() }
}

// Each worker owns one pollable timer. The offered schedule stays absolute;
// a monotonic one-shot waits for its remaining duration without time.Sleep's
// sub-millisecond netpoll timeout rounding. No socket or server setting changes.
type httpRequestTimer struct {
	file            *os.File
	raw             syscall.RawConn
	baseGo          time.Time
	baseMono        int64
	calibrationSpan time.Duration
}

func newHTTPRequestTimer() (*httpRequestTimer, error) {
	const clockMonotonic = 1
	fd, _, errno := syscall.Syscall(syscall.SYS_TIMERFD_CREATE, clockMonotonic, syscall.O_CLOEXEC|syscall.O_NONBLOCK, 0)
	if errno != 0 {
		return nil, errno
	}
	file := os.NewFile(fd, "HTTP request timer")
	if file == nil {
		syscall.Close(int(fd))
		return nil, fmt.Errorf("wrap request timer descriptor")
	}
	raw, err := file.SyscallConn()
	if err != nil {
		file.Close()
		return nil, err
	}
	timer := &httpRequestTimer{file: file, raw: raw, calibrationSpan: time.Hour}
	// Both clocks use CLOCK_MONOTONIC on this pinned Linux/amd64 Go build.
	// Pick the narrowest bracket. Anchoring to the BEFORE sample introduces
	// only a bounded positive bias, never an early offered request.
	for i := 0; i < 32; i++ {
		before := time.Now()
		var mono syscall.Timespec
		_, _, errno := syscall.Syscall(syscall.SYS_CLOCK_GETTIME, 1, uintptr(unsafe.Pointer(&mono)), 0)
		after := time.Now()
		if errno != 0 {
			file.Close()
			return nil, errno
		}
		span := after.Sub(before)
		if span < timer.calibrationSpan {
			timer.baseGo, timer.baseMono, timer.calibrationSpan = before, mono.Nano(), span
		}
	}
	if timer.calibrationSpan > 50*time.Microsecond {
		file.Close()
		return nil, fmt.Errorf("monotonic clock calibration bracket too wide: %v", timer.calibrationSpan)
	}
	return timer, nil
}

func (t *httpRequestTimer) close() error { return t.file.Close() }

func (t *httpRequestTimer) wait(due time.Time) error {
	delay := time.Until(due)
	if delay <= 0 {
		return nil
	}
	if err := t.armAbsolute(t.absoluteSpec(due)); err != nil {
		return err
	}
	var count [8]byte
	if _, err := io.ReadFull(t.file, count[:]); err != nil {
		return err
	}
	if count != [8]byte{1} {
		return fmt.Errorf("unexpected request timer expirations: %x", count)
	}
	return nil
}

type httpTimerSpec struct{ interval, value syscall.Timespec }

func (t *httpRequestTimer) absoluteSpec(due time.Time) httpTimerSpec {
	ns := t.baseMono + due.Sub(t.baseGo).Nanoseconds()
	if ns <= 0 {
		ns = 1
	}
	return httpTimerSpec{value: syscall.NsecToTimespec(ns)}
}

func (t *httpRequestTimer) armAbsolute(spec httpTimerSpec) error {
	const timerAbsolute = 1
	var errno syscall.Errno
	if err := t.raw.Control(func(fd uintptr) {
		_, _, errno = syscall.Syscall6(syscall.SYS_TIMERFD_SETTIME, fd, timerAbsolute, uintptr(unsafe.Pointer(&spec)), 0, 0, 0)
	}); err != nil {
		return err
	}
	if errno != 0 {
		return errno
	}
	return nil
}
