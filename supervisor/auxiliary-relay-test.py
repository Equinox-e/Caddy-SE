"""Root-run Linux transport regression probe; not a performance benchmark."""
import argparse
import array
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import signal
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--router', type=Path, required=True)
p.add_argument('--output', type=Path, required=True)
a = p.parse_args()
assert os.geteuid() == 0
a.output.mkdir(exist_ok=False)
a.output.chmod(0o755)
broker = a.output / 'broker.py'
broker.write_text('''#!/usr/bin/python3
import array,json,os,signal,socket,sys
from pathlib import Path
path=Path(sys.argv[1])/(sys.argv[2]+'.sock')
s=socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET);s.bind(str(path));path.chmod(0o600);s.listen()
signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
try:
 while True:
  ch,_=s.accept()
  with ch:
   data,anc,flags,_=ch.recvmsg(1,socket.CMSG_SPACE(4));assert data==b'\\x01' and flags==0 and len(anc)==1
   f=array.array('i');f.frombytes(anc[0][2]);assert len(f)==1
   with socket.socket(fileno=f[0]) as c:
    c.settimeout(5);data=b''
    while len(data)<int(sys.argv[3]):data+=c.recv(int(sys.argv[3])-len(data))
    import hashlib
    c.sendall(json.dumps({'sha256':hashlib.sha256(data).hexdigest(),'peer_ip':c.getpeername()[0]}).encode()+b'\\n')
finally:s.close();path.unlink(missing_ok=True)
''')
broker.chmod(0o755)

def hello(host):
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).wrap_bio(incoming, outgoing, server_hostname=host)
    try: c.do_handshake()
    except ssl.SSLWantReadError: pass
    return outgoing.read()

aux_hello, managed_hello = hello('aux.example'), hello('client.example')

def exact(c, n):
    data = bytearray()
    while len(data) < n:
        chunk = c.recv(n - len(data))
        assert chunk, ('unexpected EOF', len(data), n)
        data.extend(chunk)
    return bytes(data)

errors, reverse_hashes, rows = [], [], []
stopped = threading.Event()
origins = []
workers = []

def serve(c):
    try:
        with c:
            c.settimeout(15)
            assert exact(c, len(aux_hello)) == aux_hello, 'ClientHello changed or prefixed'
            mode = exact(c, 1)
            if mode == b'X':
                c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
                return
            if mode == b'R':
                c.sendall(b'ready'); c.shutdown(socket.SHUT_WR)
                h = hashlib.sha256()
                while data := c.recv(65536): h.update(data)
                reverse_hashes.append(h.hexdigest())
                return
            if mode == b'S': time.sleep(.4)
            c.sendall(aux_hello + mode)
            while data := c.recv(65536): c.sendall(data)
            c.shutdown(socket.SHUT_WR)
    except Exception as e:
        errors.append(repr(e))

def accept_loop(s):
    s.settimeout(.1)
    while not stopped.is_set():
        try: c, _ = s.accept()
        except socket.timeout: continue
        t = threading.Thread(target=serve, args=(c,)); t.start(); workers.append(t)

for family, address in [(socket.AF_INET, '127.0.0.1'), (socket.AF_INET6, '::1')]:
    s = socket.socket(family); s.bind((address, 0)); s.listen(64)
    t = threading.Thread(target=accept_loop, args=(s,)); t.start()
    origins.append((s, t, address))

runtime = Path(tempfile.mkdtemp(prefix='bedolaga-vpn-relay-'))
runtime.chmod(0o700); os.chown(runtime, 10001, 10001)
config = runtime / 'xray.json'; config.write_text('{}'); config.chmod(0o600); os.chown(config, 10001, 10001)
plan = runtime / 'front.routes'
listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, 0); listener.bind(('127.0.0.1', 0)); listener.listen(64)
port = listener.getsockname()[1]
with socket.socket() as absent:
    absent.bind(('127.0.0.1', 0)); refused_port = absent.getsockname()[1]
routes = 'H\t31111\tclient.example\n'
routes += 'T\t%d\taux.example\t127.0.0.1\n' % origins[0][0].getsockname()[1]
routes += 'T\t%d\tipv6.example\t::1\n' % origins[1][0].getsockname()[1]
routes += 'T\t%d\trefused.example\t127.0.0.1\n' % refused_port

def setup():
    os.setgroups([]); os.setgid(10001); os.setuid(10001)
    plan.write_text('BDFR3 %d 3000000000 1\n' % os.getpid() + routes); plan.chmod(0o600)

log_path = a.output / 'router.log'
proc = None

def connect():
    c = socket.socket(socket.AF_INET, socket.SOCK_STREAM, 0)
    c.settimeout(15); c.connect(('127.0.0.1', port)); return c

def echo(payload, mode=b'E', fragmented=False):
    with connect() as c:
        prefix = aux_hello + mode
        if fragmented:
            c.sendall(prefix[:8]); time.sleep(.03); c.sendall(prefix[8:])
        else: c.sendall(prefix)
        def send(): c.sendall(payload); c.shutdown(socket.SHUT_WR)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            future = pool.submit(send)
            assert exact(c, len(prefix) + len(payload)) == prefix + payload
            assert c.recv(1) == b'', 'missing upstream EOF'
            future.result(timeout=15)

try:
    with log_path.open('w') as log:
        proc = subprocess.Popen([str(a.router.resolve()), str(listener.fileno()), str(plan), str(runtime),
                                 '31111', str(broker.resolve()), str(len(managed_hello)), 'unused', 'unused'],
                                pass_fds=(listener.fileno(),), preexec_fn=setup, stdout=log, stderr=log)
        listener.close()
        deadline = time.monotonic() + 6
        while '"native_frontend_pid"' not in log_path.read_text():
            assert proc.poll() is None, log_path.read_text()
            assert time.monotonic() < deadline
            time.sleep(.01)
        baseline_fds = len(list(Path('/proc/%d/fd' % proc.pid).iterdir()))
        payload = bytes(range(256)) * 32768
        echo(payload, fragmented=True)
        rows.append({'case': 'fragmented-unread-hello-8MiB-bidirectional-halfclose', 'passed': True})
        with concurrent.futures.ThreadPoolExecutor(9) as pool:
            slow = pool.submit(echo, payload, b'S')
            peers = [pool.submit(echo, payload[:65536]) for _ in range(8)]
            for f in peers: f.result(timeout=10)
            slow.result(timeout=15)
        rows.append({'case': 'slow-reader-backpressure-and-eight-parallel-flows', 'passed': True})
        with connect() as c:
            c.sendall(aux_hello + b'E'); assert exact(c, len(aux_hello) + 1) == aux_hello + b'E'
            time.sleep(3.3)
            c.sendall(b'alive'); assert exact(c, 5) == b'alive'
            c.shutdown(socket.SHUT_WR); assert c.recv(1) == b''
        rows.append({'case': 'established-relay-survives-matching-and-handoff-deadlines', 'passed': True})
        with connect() as c:
            c.sendall(aux_hello + b'R'); assert exact(c, 5) == b'ready'; assert c.recv(1) == b''
            c.sendall(payload); c.shutdown(socket.SHUT_WR)
        deadline = time.monotonic() + 5
        while not reverse_hashes and time.monotonic() < deadline: time.sleep(.01)
        assert reverse_hashes == [hashlib.sha256(payload).hexdigest()]
        rows.append({'case': 'upstream-halfclose-preserves-continuing-upload', 'passed': True})
        with connect() as c:
            c.sendall(managed_hello)
            received = b''
            while not received.endswith(b'\n'): received += c.recv(4096)
            assert json.loads(received) == {'sha256': hashlib.sha256(managed_hello).hexdigest(), 'peer_ip': '127.0.0.1'}
        rows.append({'case': 'mixed-managed-handoff-unread-bytes-and-source-ip', 'passed': True})
        with connect() as c:
            c.sendall(hello('refused.example'))
            try: assert c.recv(1) == b''
            except ConnectionResetError: pass
        echo(b'after-refusal')
        rows.append({'case': 'refused-backend-isolated', 'passed': True})
        with connect() as c:
            c.sendall(aux_hello + b'X')
            try: assert c.recv(1) == b''
            except ConnectionResetError: pass
        echo(b'after-upstream-reset')
        rows.append({'case': 'upstream-reset-isolated-without-sigpipe-process-exit', 'passed': True})
        # IPv6 origin expects the same verified ClientHello; use its SNI route by
        # temporarily changing the origin's expected bytes after IPv4 workers finish.
        original_hello = aux_hello
        aux_hello = hello('ipv6.example')
        echo(b'ipv6')
        aux_hello = original_hello
        rows.append({'case': 'ipv6-loopback-relay', 'passed': True})
        with connect() as c:
            assert c.recv(1) == b''
        rows.append({'case': 'matching-timeout-remains-an-error-at-default-log-level', 'passed': True})
        for _ in range(32): echo(b'fd-reclamation')
        time.sleep(.2)
        final_fds = len(list(Path('/proc/%d/fd' % proc.pid).iterdir()))
        assert final_fds == baseline_fds, (baseline_fds, final_fds)
        assert not errors, errors
        rows.append({'case': 'connection-and-pipe-fd-reclamation', 'passed': True, 'baseline_fds': baseline_fds, 'final_fds': final_fds})
        proc.send_signal(signal.SIGTERM); assert proc.wait(timeout=6) == 0
        assert not runtime.exists(), 'private runtime cleanup failed'
        messages = [json.loads(line) for line in log_path.read_text().splitlines() if line.startswith('{')]
        assert any(m.get('msg') == 'native frontend ready' and m['level'] == 'info' for m in messages)
        assert any(m.get('msg') == 'upstream connection failed' and m['level'] == 'error' for m in messages)
        assert any(m.get('msg') == 'matching timeout' and m['level'] == 'error' for m in messages)
        assert all(m['ts'] > 1700000000 for m in messages if 'ts' in m)
        rows.append({'case': 'default-json-logging-wall-clock-and-clean-stop', 'passed': True})
finally:
    if proc and proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
        try: proc.wait(timeout=6)
        except subprocess.TimeoutExpired: proc.kill(); proc.wait(timeout=3)
    stopped.set()
    for s, t, _ in origins: t.join(timeout=2); s.close()
    for t in workers: t.join(timeout=16)
    (a.output / 'results.json').write_text(json.dumps({'rows': rows, 'errors': errors, 'performance_qualified': False}, indent=2))
assert len(rows) == 11
print(json.dumps({'complete': True, 'cases': len(rows), 'performance_qualified': False}))
