//go:build linux

package l4proxy

import (
	"fmt"
	"github.com/mholt/caddy-l4/layer4"
	"go.uber.org/zap"
	"golang.org/x/sys/unix"
	"net"
	"os"
	"path/filepath"
	"time"
)

const fdHandoffSupported = true

type handoffIdentity struct{ directory, socket unix.Stat_t }

func inspectHandoffSocket(path string) (handoffIdentity, error) {
	var id handoffIdentity
	if err := unix.Lstat(filepath.Dir(path), &id.directory); err != nil {
		return id, err
	}
	d := id.directory
	trusted := d.Uid == uint32(os.Geteuid()) || (d.Gid == uint32(os.Getegid()) && d.Mode&0060 == 0060)
	if d.Mode&unix.S_IFMT != unix.S_IFDIR || d.Mode&0007 != 0 || !trusted {
		return id, fmt.Errorf("handoff directory must be private and owned by this runtime or its shared group")
	}
	if err := unix.Lstat(path, &id.socket); err != nil {
		return id, err
	}
	s := id.socket
	if s.Mode&unix.S_IFMT != unix.S_IFSOCK || s.Nlink != 1 || s.Uid != d.Uid || s.Gid != d.Gid || s.Mode&0007 != 0 {
		return id, fmt.Errorf("handoff socket ownership or type differs from its private directory")
	}
	return id, nil
}

// The helper receives the original accepted socket, not an upstream relay.
// Once sendmsg succeeds ownership is committed: errors terminate this handling
// attempt rather than introducing a second reader through a TCP fallback.
func (h *Handler) handoffFD(down *layer4.Connection) error {
	if !down.KernelPeekReady() {
		return fmt.Errorf("FD handoff requires unconsumed MSG_PEEK matching")
	}
	tcp, ok := down.Conn.(*net.TCPConn)
	if !ok {
		return fmt.Errorf("FD handoff requires raw TCP")
	}
	identity, err := inspectHandoffSocket(h.FDHandoffSocket)
	if err != nil {
		return err
	}
	channel, err := net.DialUnix("unixpacket", nil, &net.UnixAddr{Name: h.FDHandoffSocket, Net: "unixpacket"})
	if err != nil {
		return err
	}
	defer channel.Close()
	if err = channel.SetWriteDeadline(time.Now().Add(time.Second)); err != nil {
		return err
	}
	raw, err := channel.SyscallConn()
	if err != nil {
		return err
	}
	var credential *unix.Ucred
	var credentialErr error
	err = raw.Control(func(fd uintptr) {
		credential, credentialErr = unix.GetsockoptUcred(int(fd), unix.SOL_SOCKET, unix.SO_PEERCRED)
	})
	if err != nil {
		return err
	}
	if credentialErr != nil {
		return credentialErr
	}
	after, err := inspectHandoffSocket(h.FDHandoffSocket)
	if err != nil {
		return err
	}
	if credential.Uid != identity.socket.Uid || after.socket.Dev != identity.socket.Dev || after.socket.Ino != identity.socket.Ino || after.directory.Dev != identity.directory.Dev || after.directory.Ino != identity.directory.Ino {
		return fmt.Errorf("handoff receiver credentials or socket identity changed")
	}
	file, err := tcp.File()
	if err != nil {
		return err
	}
	defer file.Close()
	n, o, err := channel.WriteMsgUnix([]byte{1}, unix.UnixRights(int(file.Fd())), nil)
	if err != nil {
		return err
	}
	if n != 1 || o == 0 {
		return fmt.Errorf("incomplete FD rights message")
	}
	prefetched, err := down.TakeKernelPeek()
	if err != nil {
		return err
	}
	h.logger.Debug("original socket handed off", zap.Bool("fd_handoff", true), zap.Uint64("prefetched", prefetched), zap.String("remote", tcp.RemoteAddr().String()))
	return nil
}
