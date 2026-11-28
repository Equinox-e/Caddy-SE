//go:build linux

package l4proxy

import (
	"net"
	"os"
	"path/filepath"
	"testing"
)

func TestHandoffSocketUsesRuntimeOwnerAndRejectsUnsafePaths(t *testing.T) {
	dir := t.TempDir()
	os.Chmod(dir, 0700)
	path := filepath.Join(dir, "backend.sock")
	listener, err := net.ListenUnix("unixpacket", &net.UnixAddr{Name: path, Net: "unixpacket"})
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	os.Chmod(path, 0600)
	id, err := inspectHandoffSocket(path)
	if err != nil {
		t.Fatal(err)
	}
	if id.socket.Uid != uint32(os.Geteuid()) {
		t.Fatal("owner was not derived from runtime")
	}
	if err = os.Chmod(dir, 0777); err != nil {
		t.Fatal(err)
	}
	if _, err = inspectHandoffSocket(path); err == nil {
		t.Fatal("world accessible directory accepted")
	}
	os.Chmod(dir, 0700)
	os.Chmod(path, 0666)
	if _, err = inspectHandoffSocket(path); err == nil {
		t.Fatal("world accessible socket accepted")
	}
	os.Chmod(path, 0600)
	link := filepath.Join(dir, "link.sock")
	if err = os.Symlink(path, link); err != nil {
		t.Fatal(err)
	}
	if _, err = inspectHandoffSocket(link); err == nil {
		t.Fatal("symlink accepted")
	}
}
