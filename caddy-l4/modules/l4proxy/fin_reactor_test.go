//go:build linux

package l4proxy

import (
	"context"
	"errors"
	"net"
	"sync"
	"testing"
	"time"
)

func finTestPair(t *testing.T) (*net.TCPConn, *net.TCPConn) {
	t.Helper()
	l, e := net.ListenTCP("tcp", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	if e != nil {
		t.Fatal(e)
	}
	defer l.Close()
	a, e := net.DialTCP("tcp", nil, l.Addr().(*net.TCPAddr))
	if e != nil {
		t.Fatal(e)
	}
	b, e := l.AcceptTCP()
	if e != nil {
		t.Fatal(e)
	}
	t.Cleanup(func() { a.Close(); b.Close() })
	return a, b
}
func TestFinReactorReadinessAndNoPayloadWake(t *testing.T) {
	r, e := newFinReactor()
	if e != nil {
		t.Fatal(e)
	}
	defer r.close()
	client, server := finTestPair(t)
	ready, release, e := r.watch(server)
	if e != nil {
		t.Fatal(e)
	}
	defer release()
	client.Write([]byte("payload"))
	select {
	case <-ready:
		t.Fatal("payload woke FIN-only watch")
	case <-time.After(20 * time.Millisecond):
	}
	client.CloseWrite()
	select {
	case <-ready:
	case <-time.After(time.Second):
		t.Fatal("FIN wake missing")
	}
	release()
	release()
	r.mu.Lock()
	remaining := len(r.watches)
	r.mu.Unlock()
	if remaining != 0 {
		t.Fatal("watch leak")
	}
}
func TestFinReactorCloseAndClosedDescriptorCleanup(t *testing.T) {
	r, e := newFinReactor()
	if e != nil {
		t.Fatal(e)
	}
	_, server := finTestPair(t)
	_, release, e := r.watch(server)
	if e != nil {
		t.Fatal(e)
	}
	server.Close()
	release()
	release()
	r.close()
	r.close()
	select {
	case <-r.done:
	case <-time.After(time.Second):
		t.Fatal("blocked epoll did not stop")
	}
}
func TestFinReactorConcurrentCancellation(t *testing.T) {
	e := &kernelReplyEngine{}
	var wg sync.WaitGroup
	for i := 0; i < 24; i++ {
		_, server := finTestPair(t)
		wg.Add(1)
		go func(c *net.TCPConn) {
			defer wg.Done()
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
			defer cancel()
			err := e.waitFINEvent(ctx, c)
			if !errors.Is(err, context.DeadlineExceeded) {
				t.Errorf("cancel returned %v", err)
			}
		}(server)
	}
	wg.Wait()
	e.mu.Lock()
	r := e.fin
	e.mu.Unlock()
	r.mu.Lock()
	remaining := len(r.watches)
	r.mu.Unlock()
	if remaining != 0 {
		t.Fatal("cancelled watch leak")
	}
	e.Close()
}
