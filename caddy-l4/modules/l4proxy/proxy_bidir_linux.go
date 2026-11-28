//go:build linux

package l4proxy

import (
	"context"
	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
	"net"
	"os"
)

func (h *Handler) tryKernelBidir(down *layer4.Connection, ups []net.Conn) bool {
	if os.Getenv("CADDY_BIDIR_DIAG") == "1" {
		h.logger.Debug("kernel bidirectional eligibility", zap.Bool("engine", h.kernelBidir != nil), zap.Bool("peek_ready", down.KernelPeekReady()), zap.Int("upstreams", len(ups)))
	}
	if h.kernelBidir == nil || !down.KernelPeekReady() || len(ups) != 1 {
		return false
	}
	d, ok := down.Conn.(*net.TCPConn)
	if !ok {
		return false
	}
	u, ok := ups[0].(*net.TCPConn)
	if !ok {
		return false
	}
	di, err := replyTCPInfo(d)
	if err != nil {
		return false
	}
	ui, err := replyTCPInfo(u)
	if err != nil {
		return false
	}
	if os.Getenv("CADDY_BIDIR_DIAG") == "1" {
		h.logger.Debug("kernel bidirectional preflight", zap.Uint8("down_state", di.State), zap.Uint8("up_state", ui.State), zap.Uint64("down_sent", di.Bytes_sent), zap.Uint64("up_received", ui.Bytes_received))
	}
	if di.State != 1 || ui.State != 1 || di.Bytes_sent != 0 || ui.Bytes_received != 0 {
		return false
	}
	if !kernelReceiveWindowSafe(d) || !kernelReceiveWindowSafe(u) {
		return false
	}
	release, err := h.kernelBidir.bidirPair(d, u)
	if err != nil {
		// After attachment queued data may already be redirected. Replaying the
		// matching buffer would duplicate it. Conservatively terminate this flow.
		h.logger.Error("kernel bidirectional attach failed", zap.Error(err))
		d.Close()
		u.Close()
		return true
	}
	defer release()
	prefetched, err := down.TakeKernelPeek()
	if err != nil {
		d.Close()
		u.Close()
		return true
	}
	if os.Getenv("CADDY_BIDIR_DIAG") == "1" {
		h.logger.Debug("kernel bidirectional attached", zap.Uint64("prefetched", prefetched))
	}
	dc, de := socketCookie(d)
	uc, ue := socketCookie(u)
	if de != nil || ue != nil {
		d.Close()
		u.Close()
		return true
	}
	ctx, cancel := context.WithCancel(down.Context)
	defer cancel()
	done := make(chan error, 2)
	observe := func(src, dst *net.TCPConn, base uint64) {
		e := h.kernelBidir.observeFIN(ctx, src, dst, base)
		if e != nil {
			cancel()
			d.Close()
			u.Close()
		}
		done <- e
	}
	go observe(d, u, 1+ui.Bytes_sent)
	go observe(u, d, 0)
	first, second := <-done, <-done
	if first != nil || second != nil {
		h.logger.Debug("kernel bidirectional interrupted", zap.Error(first), zap.NamedError("second", second))
	}
	var read, written uint64
	if de == nil {
		h.kernelBidir.counters.Lookup(dc, &read)
	}
	if ue == nil {
		h.kernelBidir.counters.Lookup(uc, &written)
	}
	if read > prefetched {
		down.RecordKernelRead(read - prefetched)
	}
	down.RecordKernelWritten(written)
	h.logger.Debug("kernel bidirectional closed", zap.Uint64("kernel_bidir_read", read), zap.Uint64("kernel_bidir_written", written))
	return true
}
