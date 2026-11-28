"""Linux native-router source lifecycle probe with a simulated broker.

This does not qualify stock-Xray restart, reload, or production integration.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--router', type=Path, required=True)
p.add_argument('--output', type=Path, required=True)
a = p.parse_args()
a.output.mkdir(exist_ok=False)
broker = a.output / 'broker.py'
broker.write_text('''#!/usr/bin/python3
import os,signal,socket,sys,time
from pathlib import Path
folder=Path(sys.argv[1]);mode=sys.argv[3];stop=False
def finish(sig,frame):
 global stop
 if mode!='stubborn':stop=True
signal.signal(signal.SIGTERM,finish);signal.signal(signal.SIGINT,finish)
if mode=='slow':
 deadline=time.monotonic()+4
 while not stop and time.monotonic()<deadline:time.sleep(.01)
if stop:sys.exit(0)
path=folder/(sys.argv[2]+'.sock');sock=socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET);sock.bind(str(path));path.chmod(0o600);sock.listen(64)
try:
 while not stop:
  if (folder/'exit-now').exists():(folder/'exit-now').unlink();sys.exit(13)
  time.sleep(.01)
finally:sock.close();path.unlink()
''')
broker.chmod(0o755)
os.chmod(a.output, 0o755)
rows = []
for case in ['term', 'int', 'startup-term', 'startup-fail', 'broker-exit', 'broker-kill', 'stubborn-term', 'partial-hello', 'replacement-file', 'replacement-symlink', 'replacement-socket']:
    runtime = Path(tempfile.mkdtemp(prefix='bedolaga-vpn-lifecycle-'))
    runtime.chmod(0o700)
    os.chown(runtime, 10001, 10001)
    config = runtime / 'xray.json'
    config.write_text('{}')
    config.chmod(0o600)
    os.chown(config, 10001, 10001)
    plan = runtime / 'front.routes'
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    listener.listen(64)
    fd = listener.fileno()

    def setup():
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
        plan.write_text('BDFR1 %d\n31111\tclient.example\n' % os.getpid())
        plan.chmod(0o600)

    log_path = a.output / (case + '.log')
    mode = 'slow' if case == 'startup-term' else 'stubborn' if case == 'stubborn-term' else 'normal'
    command = [str(a.router.resolve()), str(fd), str(plan), str(runtime), '31111',
               '/nonexistent-broker' if case == 'startup-fail' else str(broker.resolve()), mode, 'unused', 'unused']
    start = time.monotonic()
    with log_path.open('w') as log:
        proc = subprocess.Popen(command, pass_fds=(fd,), preexec_fn=setup, stdout=log, stderr=log)
        listener.close()
        child = None
        probe = None
        replacement = None
        try:
            if case == 'startup-term':
                time.sleep(.1)
                children = Path('/proc/%d/task/%d/children' % (proc.pid, proc.pid)).read_text().split()
                if len(children) != 1:
                    raise RuntimeError('expected one broker during interrupted startup')
                child = int(children[0])
            elif case != 'startup-fail':
                deadline = time.monotonic() + 6
                while time.monotonic() < deadline:
                    lines = log_path.read_text().splitlines()
                    ready = [json.loads(line) for line in lines if line.startswith('{')]
                    if ready:
                        child = ready[0]['backend_supervisor_pid']
                        break
                    if proc.poll() is not None:
                        raise RuntimeError('router exited before mock readiness')
                    time.sleep(.01)
                if child is None:
                    raise RuntimeError('mock readiness timeout')
            if case in ['term', 'startup-term', 'stubborn-term']:
                proc.send_signal(signal.SIGTERM)
            elif case == 'int':
                proc.send_signal(signal.SIGINT)
            elif case.startswith('replacement-'):
                inbox = runtime / '31111.sock'
                inbox.rename(runtime / 'retained-original.sock')
                if case == 'replacement-file':
                    inbox.write_text('preserve replacement')
                    inbox.chmod(0o600)
                    os.chown(inbox, 10001, 10001)
                elif case == 'replacement-symlink':
                    inbox.symlink_to('retained-original.sock')
                else:
                    replacement = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                    replacement.bind(str(inbox))
                    inbox.chmod(0o600)
                    os.chown(inbox, 10001, 10001)
                os.kill(child, signal.SIGKILL)
            elif case == 'broker-kill':
                os.kill(child, signal.SIGKILL)
            elif case == 'broker-exit':
                (runtime / 'exit-now').touch()
            elif case == 'partial-hello':
                probe = socket.create_connection(('127.0.0.1', port), timeout=5)
                probe.sendall(b'\x16\x03\x01\x00\x20\x01')
                probe.settimeout(4)
                try:
                    closed = probe.recv(1) == b''
                except ConnectionResetError:
                    closed = True
                if not closed:
                    raise RuntimeError('partial hello was not expired')
                proc.send_signal(signal.SIGTERM)
            code = proc.wait(timeout=7)
            with socket.socket() as check:
                check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                check.bind(('127.0.0.1', port))
            child_alive = child is not None and Path('/proc/%d' % child).exists()
            remaining = [f.name for f in runtime.iterdir()] if runtime.exists() else []
            expected_success = case in ['term', 'int', 'startup-term', 'stubborn-term', 'partial-hello']
            row = {'case': case, 'exit_code': code, 'seconds': time.monotonic() - start,
                   'exit_status_ok': (code == 0) if expected_success else (code != 0),
                   'listener_released': True, 'broker_alive': child_alive,
                   'private_directory_removed': not runtime.exists(), 'remaining_paths': remaining,
                   'runtime_directory': str(runtime)}
            if case.startswith('replacement-'):
                row['replacement_preserved'] = set(remaining) == {'31111.sock', 'retained-original.sock'}
                row['passed'] = row['exit_status_ok'] and not child_alive and row['replacement_preserved']
            else:
                row['passed'] = row['exit_status_ok'] and not child_alive and row['private_directory_removed']
            rows.append(row)
            (a.output / 'results.json').write_text(json.dumps(rows, indent=2))
            print(json.dumps(row), flush=True)
        finally:
            if probe:
                probe.close()
            if replacement:
                replacement.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            if child and Path('/proc/%d' % child).exists():
                os.kill(child, signal.SIGKILL)
terminal = {'complete': True, 'cases': len(rows), 'all_checks_passed': all(r['passed'] for r in rows),
            'router_sha256': hashlib.sha256(a.router.read_bytes()).hexdigest(),
            'mock_broker_only': True, 'stock_xray_reload_restart_qualified': False}
(a.output / 'terminal.json').write_text(json.dumps(terminal, indent=2))
print(json.dumps(terminal), flush=True)
