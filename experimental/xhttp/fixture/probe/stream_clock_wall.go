//go:build !linux

package main

import "time"

const streamClockMonotonic = false

func streamTick() (int64, error) {
	return time.Now().UnixNano(), nil
}
