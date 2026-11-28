//go:build linux

package l4proxy

import (
	"context"
	"errors"
	"golang.org/x/sys/unix"
	"net"
	"sync"
)

// FIN-only reactor: payload stays in sockmap, with no EPOLLIN subscription.
// Original descriptors are registered under RawConn.Control. Cleanup also uses
// Control, so a closed/reused descriptor cannot remove a different connection.
type finReactor struct {
	mu       sync.Mutex
	fd, wake int
	next     uint64
	watches  map[uint64]chan uint32
	closing  bool
	once     sync.Once
	done     chan struct{}
}

func newFinReactor() (*finReactor, error) {
	fd, err := unix.EpollCreate1(unix.EPOLL_CLOEXEC)
	if err != nil {
		return nil, err
	}
	wake, err := unix.Eventfd(0, unix.EFD_NONBLOCK|unix.EFD_CLOEXEC)
	if err != nil {
		unix.Close(fd)
		return nil, err
	}
	if err = unix.EpollCtl(fd, unix.EPOLL_CTL_ADD, wake, &unix.EpollEvent{Events: unix.EPOLLIN}); err != nil {
		unix.Close(wake)
		unix.Close(fd)
		return nil, err
	}
	r := &finReactor{fd: fd, wake: wake, watches: make(map[uint64]chan uint32), done: make(chan struct{})}
	go r.run()
	return r, nil
}
func (r *finReactor) run() {
	defer close(r.done)
	events := make([]unix.EpollEvent, 256)
	for {
		n, err := unix.EpollWait(r.fd, events, -1)
		if err == unix.EINTR {
			continue
		}
		if err != nil {
			return
		}
		for _, ev := range events[:n] {
			id := uint64(uint32(ev.Fd)) | uint64(uint32(ev.Pad))<<32
			if id == 0 {
				return
			}
			r.mu.Lock()
			channel := r.watches[id]
			if channel != nil {
				select {
				case channel <- ev.Events:
				default:
				}
			}
			r.mu.Unlock()
		}
	}
}
func (r *finReactor) watch(conn *net.TCPConn) (<-chan uint32, func(), error) {
	raw, err := conn.SyscallConn()
	if err != nil {
		return nil, nil, err
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.closing {
		return nil, nil, errors.New("FIN reactor closing")
	}
	select {
	case <-r.done:
		return nil, nil, errors.New("FIN reactor stopped")
	default:
	}
	r.next++
	if r.next == 0 {
		return nil, nil, errors.New("FIN watch identifier overflow")
	}
	id := r.next
	channel := make(chan uint32, 1)
	r.watches[id] = channel
	outer := raw.Control(func(fd uintptr) {
		err = unix.EpollCtl(r.fd, unix.EPOLL_CTL_ADD, int(fd), &unix.EpollEvent{Fd: int32(id), Pad: int32(id >> 32), Events: unix.EPOLLRDHUP | unix.EPOLLHUP | unix.EPOLLERR | unix.EPOLLONESHOT})
	})
	if outer != nil {
		err = outer
	}
	if err != nil {
		delete(r.watches, id)
		return nil, nil, err
	}
	var once sync.Once
	release := func() {
		once.Do(func() {
			r.mu.Lock()
			defer r.mu.Unlock()
			delete(r.watches, id)
			if !r.closing {
				_ = raw.Control(func(fd uintptr) { _ = unix.EpollCtl(r.fd, unix.EPOLL_CTL_DEL, int(fd), nil) })
			}
		})
	}
	return channel, release, nil
}
func (r *finReactor) close() {
	r.once.Do(func() {
		r.mu.Lock()
		r.closing = true
		r.mu.Unlock()
		// Closing epoll alone need not wake a thread already blocked in EpollWait.
		for {
			_, err := unix.Write(r.wake, []byte{1, 0, 0, 0, 0, 0, 0, 0})
			if err != unix.EINTR {
				break
			}
		}
		<-r.done
		unix.Close(r.wake)
		unix.Close(r.fd)
	})
}
func (e *kernelReplyEngine) waitFINEvent(ctx context.Context, conn *net.TCPConn) error {
	e.mu.Lock()
	if e.fin == nil {
		reactor, err := newFinReactor()
		if err != nil {
			e.mu.Unlock()
			return err
		}
		e.fin = reactor
	}
	reactor := e.fin
	e.mu.Unlock()
	ready, release, err := reactor.watch(conn)
	if err != nil {
		return err
	}
	defer release()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-reactor.done:
		return errors.New("FIN reactor stopped")
	case mask := <-ready:
		if mask&unix.EPOLLERR != 0 {
			raw, err := conn.SyscallConn()
			if err != nil {
				return err
			}
			socketError := 0
			outer := raw.Control(func(fd uintptr) { socketError, err = unix.GetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_ERROR) })
			if outer != nil {
				return outer
			}
			if err != nil {
				return err
			}
			if socketError != 0 {
				return unix.Errno(socketError)
			}
			return errors.New("socket reported EPOLLERR without SO_ERROR")
		}
		return nil
	}
}
