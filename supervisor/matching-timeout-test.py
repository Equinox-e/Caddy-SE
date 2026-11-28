"""Linux root-run native matching deadlines and unread-socket handoff probe.

The simulated broker verifies transport semantics, not stock-Xray performance.
Each run requires a fresh output directory and preserves its logs/results.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import ssl
import subprocess
import tempfile
import time

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--router', type=Path, required=True)
p.add_argument('--output', type=Path, required=True)
a = p.parse_args()
a.output.mkdir(exist_ok=False)
a.output.chmod(0o755)
broker = a.output / 'broker.py'
broker.write_text('''#!/usr/bin/python3
import array,hashlib,json,os,signal,socket,sys
from pathlib import Path
folder=Path(sys.argv[1]);path=folder/(sys.argv[2]+'.sock')
s=socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET);s.bind(str(path));path.chmod(0o600);s.listen(32)
def stop(sig,frame):raise SystemExit(0)
signal.signal(signal.SIGTERM,stop);signal.signal(signal.SIGINT,stop)
try:
 while True:
  channel,_=s.accept()
  with channel:
   data,anc,flags,addr=channel.recvmsg(1,socket.CMSG_SPACE(4))
   assert data==b'\\x01' and len(anc)==1 and flags==0
   fds=array.array('i');fds.frombytes(anc[0][2]);assert len(fds)==1
   with socket.socket(fileno=fds[0]) as client:
    client.settimeout(2);payload=b''
    while len(payload)<int(sys.argv[3]):
     chunk=client.recv(int(sys.argv[3])-len(payload))
     if not chunk:raise RuntimeError('truncated original TCP payload')
     payload+=chunk
    evidence={'sha256':hashlib.sha256(payload).hexdigest(),'peer_ip':client.getpeername()[0]}
    client.sendall(json.dumps(evidence).encode()+b'\\n')
finally:s.close();path.unlink(missing_ok=True)
''')
broker.chmod(0o755)
incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
client = context.wrap_bio(incoming, outgoing, server_hostname='client.example')
try:
    client.do_handshake()
except ssl.SSLWantReadError:
    pass
hello = outgoing.read()
assert hello.startswith(b'\x16') and b'client.example' in hello
rows = []
cases = [
    ('legacy-timely', 'BDFR1 {pid}', 'timely', 3.0),
    ('short-idle', 'BDFR2 {pid} 120000000', 'idle', .12),
    ('long-idle', 'BDFR2 {pid} 650000000', 'idle', .65),
    ('partial-expiry', 'BDFR2 {pid} 120000000', 'partial', .12),
    ('timely-handoff', 'BDFR2 {pid} 650000000', 'timely', .65),
    ('fragmented-handoff', 'BDFR2 {pid} 650000000', 'fragmented', .65),
    ('late-handoff-refused', 'BDFR2 {pid} 120000000', 'late', .12),
    ('maximum-duration', 'BDFR2 {pid} 9223372036854775807', 'timely', 0),
]
for invalid in ['0', '-1', '9223372036854775808', '18446744073709551616', 'garbage', '1 extra']:
    cases.append(('invalid-' + invalid.replace(' ', '-'), 'BDFR2 {pid} ' + invalid, 'invalid', 0))
cases.append(('legacy-extra', 'BDFR1 {pid} extra', 'invalid', 0))
for name, header, mode, timeout in cases:
    runtime = Path(tempfile.mkdtemp(prefix='bedolaga-vpn-timeout-'))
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
    listener.listen(32)

    def setup():
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)
        plan.write_text(header.format(pid=os.getpid()) + '\n31111\tclient.example\n')
        plan.chmod(0o600)

    log_path = a.output / (name + '.log')
    command = [str(a.router.resolve()), str(listener.fileno()), str(plan), str(runtime),
               '31111', str(broker.resolve()), str(len(hello)), 'unused', 'unused']
    proc = None
    try:
        with log_path.open('w') as log:
            proc = subprocess.Popen(command, pass_fds=(listener.fileno(),), preexec_fn=setup,
                                    stdout=log, stderr=log)
            listener.close()
            if mode == 'invalid':
                code = proc.wait(timeout=3)
                assert code == 2, (name, code)
                assert not (runtime / '31111.sock').exists()
                row = {'case': name, 'invalid_plan_rejected_before_backend': True, 'exit_code': code}
            else:
                deadline = time.monotonic() + 6
                while not log_path.read_text().startswith('{'):
                    assert proc.poll() is None, (name, log_path.read_text())
                    assert time.monotonic() < deadline, (name, 'readiness timeout')
                    time.sleep(.01)
                with socket.create_connection(('127.0.0.1', port), timeout=3) as probe:
                    start = time.monotonic()
                    probe.settimeout(2)
                    if mode == 'timely':
                        probe.sendall(hello)
                    elif mode == 'fragmented':
                        probe.sendall(hello[:8])
                        time.sleep(.2)
                        probe.sendall(hello[8:])
                    elif mode == 'partial':
                        probe.sendall(hello[:8])
                    elif mode == 'late':
                        time.sleep(.25)
                        try:
                            probe.sendall(hello)
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                    received = b''
                    while not received.endswith(b'\n'):
                        try:
                            chunk = probe.recv(4096)
                        except ConnectionResetError:
                            chunk = b''
                        if not chunk:
                            break
                        received += chunk
                    elapsed = time.monotonic() - start
                    if mode in ['timely', 'fragmented']:
                        evidence = json.loads(received)
                        assert evidence == {'sha256': hashlib.sha256(hello).hexdigest(), 'peer_ip': '127.0.0.1'}
                    else:
                        assert received == b'', (name, received)
                        assert elapsed >= timeout * .75, (name, 'expired too early', elapsed)
                        assert elapsed < timeout + .5, (name, 'expired too late', elapsed)
                proc.send_signal(signal.SIGTERM)
                code = proc.wait(timeout=5)
                assert code == 0, (name, code)
                assert not runtime.exists(), (name, 'runtime cleanup failed')
                row = {'case': name, 'elapsed_seconds': elapsed, 'timeout_seconds': timeout,
                       'handoff_verified': mode in ['timely', 'fragmented'], 'exit_code': code}
            assert 'Sanitizer' not in log_path.read_text(), log_path.read_text()
            row['passed'] = True
            rows.append(row)
            (a.output / 'results.json').write_text(json.dumps(rows, indent=2))
            print(json.dumps(row), flush=True)
    finally:
        listener.close()
        if proc is not None and proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
        # Invalid plans intentionally stop before the router's owned-runtime cleanup.
        if runtime.exists():
            assert set(f.name for f in runtime.iterdir()) <= {'front.routes', 'xray.json'}
            for f in runtime.iterdir():
                f.unlink()
            runtime.rmdir()
terminal = {'complete': True, 'cases': len(rows), 'all_checks_passed': all(r['passed'] for r in rows),
            'router_sha256': hashlib.sha256(a.router.read_bytes()).hexdigest(),
            'mock_broker_only': True, 'performance_qualified': False}
(a.output / 'terminal.json').write_text(json.dumps(terminal, indent=2))
print(json.dumps(terminal), flush=True)
