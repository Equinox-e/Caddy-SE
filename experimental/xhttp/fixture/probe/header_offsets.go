package main

import (
	"encoding/binary"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"sync"
)

const maxHeaderMarks = 12000
const maxLedgerSockets = 256

type headerOffset struct {
	Stream uint32
	End    uint64
}

type headerLedger struct {
	header   [9]byte
	used     int
	left     int
	offset   uint64
	pending  bool
	stream   uint32
	ends     []headerOffset
	overflow bool
}

// This ledger inspects frame headers and skips compressed fields and bodies.
func (m *headerLedger) add(p []byte) {
	for len(p) > 0 && !m.overflow {
		if m.used < len(m.header) {
			n := copy(m.header[m.used:], p)
			m.used += n
			m.offset += uint64(n)
			p = p[n:]
			if m.used < len(m.header) {
				return
			}
			m.left = int(m.header[0])<<16 | int(m.header[1])<<8 | int(m.header[2])
			m.stream = binary.BigEndian.Uint32(m.header[5:9]) & 0x7fffffff
			m.pending = m.header[3] == 1 && m.header[4]&5 == 5 && m.stream != 0
		}
		n := min(m.left, len(p))
		m.offset += uint64(n)
		m.left -= n
		p = p[n:]
		if m.left == 0 {
			m.used = 0
			if m.pending {
				if len(m.ends) == maxHeaderMarks {
					m.overflow = true
					return
				}
				m.ends = append(m.ends, headerOffset{m.stream, m.offset})
			}
		}
	}
}

type headerConn struct {
	net.Conn
	outbound    bool
	byDirection sync.Mutex
	meta        sync.Mutex
	seen        headerLedger
}

func (c *headerConn) Read(p []byte) (int, error) {
	if c.outbound {
		return c.Conn.Read(p)
	}
	c.byDirection.Lock()
	defer c.byDirection.Unlock()
	n, err := c.Conn.Read(p)
	c.meta.Lock()
	c.seen.add(p[:n])
	c.meta.Unlock()
	return n, err
}

func (c *headerConn) Write(p []byte) (int, error) {
	if !c.outbound {
		return c.Conn.Write(p)
	}
	c.byDirection.Lock()
	defer c.byDirection.Unlock()
	n, err := c.Conn.Write(p)
	c.meta.Lock()
	c.seen.add(p[:n])
	c.meta.Unlock()
	return n, err
}

type headerSocket struct {
	Port int
	Ends []headerOffset
}

type headerSockets struct {
	mu          sync.Mutex
	connections []*headerConn
}

func (s *headerSockets) track(conn net.Conn, outbound bool) (*headerConn, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if len(s.connections) >= maxLedgerSockets {
		conn.Close()
		return nil, fmt.Errorf("header metadata socket limit reached")
	}
	tracked := &headerConn{Conn: conn, outbound: outbound}
	s.connections = append(s.connections, tracked)
	return tracked, nil
}

func (s *headerSockets) dump(label string) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	var sockets []headerSocket
	for _, conn := range s.connections {
		conn.meta.Lock()
		if conn.seen.overflow {
			conn.meta.Unlock()
			return fmt.Errorf("header metadata limit reached")
		}
		if len(conn.seen.ends) != 0 {
			address := conn.LocalAddr()
			if conn.outbound {
				address = conn.RemoteAddr()
			}
			sockets = append(sockets, headerSocket{address.(*net.TCPAddr).Port, append([]headerOffset(nil), conn.seen.ends...)})
		}
		conn.meta.Unlock()
	}
	raw, err := json.Marshal(sockets)
	if err != nil {
		return err
	}
	_, err = fmt.Fprintf(os.Stderr, "%s %s\n", label, raw)
	return err
}

type headerListener struct {
	net.Listener
	sockets *headerSockets
}

func (l headerListener) Accept() (net.Conn, error) {
	conn, err := l.Listener.Accept()
	if err != nil {
		return nil, err
	}
	return l.sockets.track(conn, true)
}
