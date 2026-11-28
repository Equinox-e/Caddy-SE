import os
import signal
import socket
import subprocess


def stop(_signal, _frame):
    raise SystemExit(0)


signal.signal(signal.SIGTERM, stop)
signal.signal(signal.SIGINT, stop)
children = []
with socket.socket() as listener:
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(('127.0.0.6', 22002))
    listener.listen(1024)
    fd = listener.fileno()
    try:
        for index in range(2):
            env = dict(os.environ, BEDOLAGA_HTTP_WORKER_COUNT='2',
                       BEDOLAGA_HTTP_WORKER_INDEX=str(index), BEDOLAGA_HTTP_WORKER_CPU_POLICY='adaptive',
                       BEDOLAGA_LAB_HTTP_UNIX_ORIGIN='/bench/origin.sock')
            children.append(subprocess.Popen(['/opt/caddy-se/caddy-se-worker', '--tls-fd', str(fd),
                '127.0.0.1', '22019', '/bench/cert.pem', '/bench/key.pem'], pass_fds=(fd,), env=env))
        listener.close()
        _, status = os.wait()
        raise SystemExit(os.waitstatus_to_exitcode(status) or 1)
    finally:
        for child in children:
            child.terminate() if child.poll() is None else None
        for child in children:
            try:
                child.wait(timeout=4)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
