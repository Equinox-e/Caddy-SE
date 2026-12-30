"""Run in the same Linux environment as socket_prestart.py."""
from socket_prestart import clear_stale
import os, socket, tempfile, fcntl
from pathlib import Path
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp).resolve()
    uid=os.geteuid()
    first=root/'vision.sock'
    second=root/'trojan.sock'
    lock=root/'vision.sock.lock'
    def expect_refusal():
        entries={p.name:p.lstat().st_ino for p in root.iterdir()}
        try:clear_stale(root,uid)
        except (RuntimeError,PermissionError,BlockingIOError):pass
        else:raise AssertionError("unsafe removal")
        assert entries=={p.name:p.lstat().st_ino for p in root.iterdir()}
    assert clear_stale(root,uid)==0
    first.write_bytes(b'other')
    expect_refusal()
    first.unlink()
    first.symlink_to(second)
    expect_refusal()
    first.unlink()
    with socket.socket(socket.AF_UNIX)as s:s.bind(str(first))
    with socket.socket(socket.AF_UNIX)as t:
        t.bind(str(second))
        t.listen()
        expect_refusal()
    with lock.open('xb') as f:
        fcntl.flock(f,fcntl.LOCK_EX)
        expect_refusal()
    root.chmod(0o770)
    expect_refusal()
    root.chmod(0o700)
    assert clear_stale(root,uid)==2
    assert lock.is_file()and clear_stale(root,uid)==0
    print('prestart refusals and cleanup OK')
