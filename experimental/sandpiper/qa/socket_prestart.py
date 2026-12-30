"""Linux pre-start hook for a dedicated, private Xray socket directory.
Run under the service supervisor, serialized with stop and start. Retains
all lock files. No user-supplied path other than the dedicated directory.
"""
import errno, fcntl, os, socket, stat as filemode
from pathlib import Path
from contextlib import ExitStack

def clear_stale(directory,owner):
    directory=Path(directory)
    if not directory.is_absolute() or directory.resolve(strict=True)!=directory:
        raise ValueError("use a canonical dedicated socket directory")
    with ExitStack() as context:
        d=os.open(directory,os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY|os.O_CLOEXEC)
        context.callback(os.close,d)
        sd=os.fstat(d)
        if sd.st_uid!=owner or sd.st_mode&0o022:
            raise PermissionError("exclusive write access required")
        fcntl.flock(d,fcntl.LOCK_EX|fcntl.LOCK_NB)
        pending=[]
        for name in ('vision.sock','trojan.sock'):
            try:
                before=os.stat(name,dir_fd=d,follow_symlinks=False)
            except FileNotFoundError:
                continue
            if before.st_uid!=owner or before.st_nlink!=1 or not filemode.S_ISSOCK(before.st_mode):
                raise PermissionError("not a service-owned socket")
            lock=name+'.lock'
            try:
                info=os.stat(lock,dir_fd=d,follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if not filemode.S_ISREG(info.st_mode) or info.st_uid!=owner or info.st_nlink!=1:
                    raise PermissionError("unexpected lock file")
                l=os.open(lock,os.O_NOFOLLOW|os.O_CLOEXEC|os.O_RDONLY|os.O_NONBLOCK,dir_fd=d)
                context.callback(os.close,l)
                if not os.path.samestat(info,os.fstat(l)):
                    raise RuntimeError("lock changed")
                fcntl.flock(l,fcntl.LOCK_EX|fcntl.LOCK_NB)
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as check:
                check.setblocking(False)
                status=check.connect_ex('/proc/self/fd/'+str(d)+'/'+name)
            if status!=errno.ECONNREFUSED:
                raise RuntimeError("live or unconfirmed socket, refusing removal")
            pending.append((name,before))
        for name,before in pending:
            now=os.stat(name,dir_fd=d,follow_symlinks=False)
            if not os.path.samestat(before,now) or now.st_ctime_ns!=before.st_ctime_ns or now.st_nlink!=1:
                raise RuntimeError("socket changed")
            os.unlink(name,dir_fd=d)
        return len(pending)
if __name__=='__main__':
    import sys
    if len(sys.argv)!=2:raise SystemExit("usage: socket_prestart.py /absolute/private/directory")
    print(clear_stale(sys.argv[1],os.geteuid()))
