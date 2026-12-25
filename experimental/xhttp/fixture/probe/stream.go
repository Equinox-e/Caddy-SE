package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"time"
)

const (
	streamContentType = "application/x-caddy-se-stream"
	streamRateHeader  = "X-Stream-Rate"
	streamCountHeader = "X-Stream-Count"
	streamStampSize   = 16
)

func validStream(rate, count int) bool {
	return rate >= 1 && rate <= 1000 && count >= rate && count <= 600*rate
}

// Run the two directions independently. The origin returns its measured
// upload distribution after receiving the complete request.
func streamFixture(w http.ResponseWriter, r *http.Request) {
	rate, errRate := strconv.Atoi(r.Header.Get(streamRateHeader))
	count, errCount := strconv.Atoi(r.Header.Get(streamCountHeader))
	if errRate != nil || errCount != nil || !validStream(rate, count) {
		http.Error(w, "invalid stream fixture parameters", http.StatusBadRequest)
		return
	}
	var hello [8]byte
	if _, err := io.ReadFull(r.Body, hello[:]); err != nil {
		http.Error(w, "missing stream start", http.StatusBadRequest)
		return
	}
	ticks, err := streamTick()
	if err != nil {
		http.Error(w, "cannot read stream clock", http.StatusInternalServerError)
		return
	}
	until := time.Duration(int64(binary.BigEndian.Uint64(hello[:])) - ticks)
	if until <= 0 || until > 2*time.Second {
		http.Error(w, "invalid stream start", http.StatusBadRequest)
		return
	}
	start := time.Now().Add(until)
	controller := http.NewResponseController(w)
	w.Header().Set("Content-Type", streamContentType)
	if _, err := w.Write(hello[:]); err != nil || controller.Flush() != nil {
		return
	}
	type samples struct {
		t   timings
		err error
	}
	upload := make(chan samples, 1)
	go func() {
		t, err := readStream(r.Body, count)
		if err == nil {
			err = streamEOF(r.Body)
		}
		upload <- samples{t, err}
	}()
	if err := writeStream(w, controller.Flush, start.Add(time.Second/time.Duration(2*rate)), rate, count); err != nil {
		return
	}
	received := <-upload
	if received.err != nil {
		return
	}
	values := received.t.summary()
	var report [16]byte
	binary.BigEndian.PutUint64(report[:8], uint64(values["p50_us"]))
	binary.BigEndian.PutUint64(report[8:], uint64(values["p99_us"]))
	_, _ = w.Write(report[:])
}

func writeStream(dst io.Writer, flush func() error, start time.Time, rate, count int) error {
	pattern := bytes.Clone(payload)
	for i := 0; i < count; i++ {
		time.Sleep(time.Until(start.Add(time.Duration(i) * time.Second / time.Duration(rate))))
		binary.BigEndian.PutUint64(pattern[:8], uint64(i))
		stamp, err := streamTick()
		if err != nil {
			return err
		}
		binary.BigEndian.PutUint64(pattern[8:streamStampSize], uint64(stamp))
		if _, err := dst.Write(pattern); err != nil {
			return err
		}
		if flush != nil {
			if err := flush(); err != nil {
				return err
			}
		}
	}
	return nil
}

func readStream(src io.Reader, count int) (timings, error) {
	buf := make([]byte, len(payload))
	samples := make(timings, 0, count)
	reference := time.Now()
	for i := 0; i < count; i++ {
		if _, err := io.ReadFull(src, buf); err != nil {
			return nil, fmt.Errorf("stream block %d: %w", i, err)
		}
		var now int64
		if streamClockMonotonic {
			var err error
			now, err = streamTick()
			if err != nil {
				return nil, err
			}
		} else {
			readAt := time.Now()
			now = readAt.UnixNano()
			wallElapsed := time.Duration(now - reference.UnixNano())
			if drift := wallElapsed - readAt.Sub(reference); drift > 100*time.Microsecond || drift < -100*time.Microsecond {
				return nil, errors.New("wall clock drift during stream measurement")
			}
		}
		if binary.BigEndian.Uint64(buf[:8]) != uint64(i) ||
			!bytes.Equal(buf[streamStampSize:], payload[streamStampSize:]) {
			return nil, fmt.Errorf("unexpected stream block %d", i)
		}
		elapsed := now - int64(binary.BigEndian.Uint64(buf[8:streamStampSize]))
		if elapsed < 0 {
			return nil, fmt.Errorf("negative transport latency in block %d", i)
		}
		samples = append(samples, elapsed/int64(time.Microsecond))
	}
	return samples, nil
}

func streamEOF(src io.Reader) error {
	var end [1]byte
	if n, err := src.Read(end[:]); n != 0 || err != io.EOF {
		return errors.New("expected end of stream after the last block")
	}
	return nil
}

func measureStream(client *http.Client, endpoint string, rate, count int, onOpen func(time.Time)) (map[string]any, error) {
	if !validStream(rate, count) {
		return nil, errors.New("stream requires 1–1000 blocks/s and at most 600 s")
	}
	pr, pw := io.Pipe()
	defer pr.Close()
	req, err := http.NewRequest(http.MethodPost, endpoint, pr)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Content-Type", streamContentType)
	req.Header.Set(streamRateHeader, strconv.Itoa(rate))
	req.Header.Set(streamCountHeader, strconv.Itoa(count))
	const lead = 750 * time.Millisecond
	ticks, err := streamTick()
	if err != nil {
		return nil, err
	}
	start := time.Now().Add(lead)
	var hello [8]byte
	binary.BigEndian.PutUint64(hello[:], uint64(ticks+int64(lead)))
	go func() {
		_, err := pw.Write(hello[:])
		if err == nil {
			err = writeStream(pw, nil, start, rate, count)
		}
		_ = pw.CloseWithError(err)
	}()
	response, err := client.Do(req)
	if err != nil {
		return nil, err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK || response.ProtoMajor != 2 {
		return nil, fmt.Errorf("stream returned %s over %s", response.Status, response.Proto)
	}
	var echoed [8]byte
	if _, err := io.ReadFull(response.Body, echoed[:]); err != nil {
		return nil, fmt.Errorf("read stream start: %w", err)
	}
	if echoed != hello || time.Until(start) <= 0 {
		return nil, errors.New("full-duplex stream was not open before measurement")
	}
	if onOpen != nil {
		onOpen(start)
	}
	down, err := readStream(response.Body, count)
	if err != nil {
		return nil, err
	}
	var report [16]byte
	if _, err := io.ReadFull(response.Body, report[:]); err != nil {
		return nil, fmt.Errorf("read upload statistics: %w", err)
	}
	if err := streamEOF(response.Body); err != nil {
		return nil, err
	}
	median := int64(binary.BigEndian.Uint64(report[:8]))
	tail := int64(binary.BigEndian.Uint64(report[8:]))
	if median < 0 || tail < median {
		return nil, errors.New("missing or invalid verified upload statistics")
	}
	return map[string]any{
		"xhttp_upload":   map[string]int64{"count": int64(count), "p50_us": median, "p99_us": tail},
		"xhttp_download": down.summary(),
		"verified_bytes": count * len(payload) * 2,
		"elapsed_us":     time.Since(start).Microseconds(),
		"mode":           "stream-one",
	}, nil
}

func measureMixed(client *http.Client, base, xhttpPath string, rate, count int, packetOffset time.Duration) (map[string]any, error) {
	type result struct {
		values map[string]any
		err    error
	}
	packets := make(chan result, 1)
	stream, err := measureStream(client, base+xhttpPath+"/", rate, count, func(start time.Time) {
		go func() {
			values, err := measureRequests(client, base, xhttpPath, "", true, rate, count, start.Add(packetOffset))
			packets <- result{values, err}
		}()
	})
	if err != nil {
		return nil, err
	}
	packet := <-packets
	if packet.err != nil {
		return nil, packet.err
	}
	return map[string]any{
		"mode":                   "mixed-xhttp",
		"packet_start_offset_us": packetOffset.Microseconds(),
		"stream_one":             stream,
		"packet_up":              packet.values,
		"verified_bytes":         stream["verified_bytes"].(int) + packet.values["verified_bytes"].(int),
		"elapsed_us":             max(stream["elapsed_us"].(int64), packet.values["elapsed_us"].(int64)+packetOffset.Microseconds()),
	}, nil
}
