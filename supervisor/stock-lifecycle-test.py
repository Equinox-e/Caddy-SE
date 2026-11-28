"""Linux source integration probe: native router + supervisor + unchanged stock Xray.

Uses a private, self-signed Trojan/TLS fixture. Not a capacity or reload test.
Run as root on an isolated test host; output contains private fixture credentials.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time

p = argparse.ArgumentParser(description=__doc__)
for name in ('router', 'supervisor', 'xray', 'output'):
    p.add_argument('--' + name, type=Path, required=True)
p.add_argument('--matching-timeout-ns', type=int,
               help='Use the BDFR2 plan with this positive matching timeout')
a = p.parse_args()
if a.matching_timeout_ns is not None and not 0 < a.matching_timeout_ns <= 2**63 - 1:
    p.error('--matching-timeout-ns must fit a positive signed 64-bit duration')
a.output.mkdir(exist_ok=False)
a.output.chmod(0o755)
expected_stock = '8ef87ac07f95617e094b8e9302ea3e0c2d0edaa7045d57b455fdee28b3c9e41e'
hashes = {key: hashlib.sha256(getattr(a, key).read_bytes()).hexdigest()
          for key in ('router', 'supervisor', 'xray')}
assert hashes['xray'] == expected_stock, 'Unexpected stock executable'


def available_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def running(pid):
    try:
        return Path('/proc/%d/stat' % pid).read_text().split(') ', 1)[1][0] != 'Z'
    except FileNotFoundError:
        return False


def exact(s, size):
    data = b''
    while len(data) < size:
        block = s.recv(size - len(data))
        if not block:
            raise RuntimeError('Early EOF')
        data += block
    return data


origin = socket.socket()
origin.bind(('127.0.0.1', 0))
origin.listen(16)
origin.settimeout(.2)
origin_port = origin.getsockname()[1]
finished = threading.Event()


def serve():
    while not finished.is_set():
        try:
            conn, _ = origin.accept()
        except socket.timeout:
            continue
        with conn:
            conn.settimeout(.2)
            while not finished.is_set():
                try:
                    data = conn.recv(65536)
                    if not data:
                        break
                    conn.sendall(data)
                except socket.timeout:
                    continue
                except OSError:
                    break


thread = threading.Thread(target=serve, daemon=True)
thread.start()
rows = []
try:
    for case in ('term', 'int', 'backend-kill', 'broker-kill'):
        directory = a.output / case
        directory.mkdir()
        runtime = Path(tempfile.mkdtemp(prefix='bedolaga-vpn-stock-lifecycle-'))
        runtime.chmod(0o700)
        os.chown(runtime, 10001, 10001)
        cert, key = directory / 'cert.pem', directory / 'key.pem'
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                        '-keyout', str(key), '-out', str(cert), '-subj', '/CN=client.example',
                        '-days', '1'], check=True, capture_output=True)
        for path in (cert, key):
            path.chmod(0o600)
            os.chown(path, 10001, 10001)
        password = secrets.token_hex(24)
        backend_port, socks_port = available_port(), available_port()
        access = runtime / 'access.log'
        server = {'log': {'access': str(access), 'loglevel': 'error'},
                  'inbounds': [{'listen': '127.0.0.1', 'port': backend_port,
                                'protocol': 'trojan', 'settings': {'clients': [{'password': password, 'email': 'probe@local'}]},
                                'streamSettings': {'network': 'tcp', 'security': 'tls',
                                                   'tlsSettings': {'certificates': [{'certificateFile': str(cert), 'keyFile': str(key)}]}}}],
                  'outbounds': [{'protocol': 'freedom', 'settings': {'finalRules': [
                      {'action': 'allow', 'network': 'tcp', 'ip': ['127.0.0.1/32'], 'port': str(origin_port)}]}}]}
        server_path = runtime / 'xray.json'
        server_path.write_text(json.dumps(server))
        server_path.chmod(0o600)
        os.chown(server_path, 10001, 10001)
        fixture_path = directory / 'server-fixture.json'
        fixture_path.write_bytes(server_path.read_bytes())
        fixture_path.chmod(0o600)
        listener = socket.socket()
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(('127.0.0.1', 0))
        listener.listen(64)
        front_port = listener.getsockname()[1]
        plan = runtime / 'front.routes'

        def setup():
            os.setgroups([])
            os.setgid(10001)
            os.setuid(10001)
            header = ('BDFR1 %d' % os.getpid() if a.matching_timeout_ns is None else
                      'BDFR2 %d %d' % (os.getpid(), a.matching_timeout_ns))
            plan.write_text(header + '\n%d\tclient.example\n' % backend_port)
            plan.chmod(0o600)

        client = {'log': {'loglevel': 'error'},
                  'inbounds': [{'listen': '127.0.0.1', 'port': socks_port, 'protocol': 'socks',
                                'settings': {'auth': 'noauth', 'udp': False}}],
                  'outbounds': [{'protocol': 'trojan', 'settings': {'servers': [{'address': '127.0.0.1',
                                  'port': front_port, 'password': password}]},
                                'streamSettings': {'network': 'tcp', 'security': 'tls',
                                                   'tlsSettings': {'serverName': 'client.example',
                                                                   'pinnedPeerCertSha256': hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()}}}]}
        client_path = directory / 'client.json'
        client_path.write_text(json.dumps(client))
        client_path.chmod(0o600)
        stock = broker = None
        connection = None
        started = time.monotonic()
        with (directory / 'router.log').open('w') as log, (directory / 'client.log').open('w') as client_log:
            proc = subprocess.Popen([str(a.router.resolve()), str(listener.fileno()), str(plan), str(runtime),
                                     str(backend_port), str(a.supervisor.resolve()), str(a.xray.resolve()),
                                     'run', '-config', str(server_path)], pass_fds=(listener.fileno(),),
                                    preexec_fn=setup, stdout=log, stderr=log)
            listener.close()
            client_proc = subprocess.Popen([str(a.xray.resolve()), 'run', '-config', str(client_path)],
                                           stdout=client_log, stderr=client_log)
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    records = [json.loads(line) for line in (directory / 'router.log').read_text().splitlines()
                               if line.startswith('{')]
                    for record in records:
                        broker = record.get('backend_supervisor_pid', broker)
                        stock = record.get('binary_child_pid', stock)
                    if broker and stock:
                        try:
                            connection = socket.create_connection(('127.0.0.1', socks_port), timeout=1)
                            break
                        except OSError:
                            pass
                    assert proc.poll() is None, 'Router exited before readiness'
                    assert client_proc.poll() is None, 'Client failed during startup'
                    time.sleep(.02)
                assert connection and broker and stock, 'Readiness timeout'
                connection.settimeout(5)
                connection.sendall(b'\x05\x01\x00')
                assert exact(connection, 2) == b'\x05\x00'
                connection.sendall(b'\x05\x01\x00\x01\x7f\x00\x00\x01' + struct.pack('!H', origin_port))
                reply = exact(connection, 4)
                assert reply[:3] == b'\x05\x00\x00'
                if reply[3] == 1:
                    exact(connection, 6)
                elif reply[3] == 4:
                    exact(connection, 18)
                else:
                    raise RuntimeError('Unexpected SOCKS address type')
                payload = secrets.token_bytes(4096)
                connection.sendall(payload)
                assert exact(connection, len(payload)) == payload, 'VPN payload mismatch'
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and (not access.exists() or 'email: probe@local' not in access.read_text()):
                    time.sleep(.02)
                accepted = [line for line in access.read_text().splitlines() if 'accepted' in line]
                assert accepted and all('127.0.0.1:' in line and 'email: probe@local' in line for line in accepted)
                (directory / 'access.log').write_bytes(access.read_bytes())
                observed_stock = hashlib.sha256(Path('/proc/%d/exe' % stock).read_bytes()).hexdigest()
                assert observed_stock == expected_stock
                injected = [json.loads(line) for line in (directory / 'router.log').read_text().splitlines()
                            if line.startswith('{') and '"injected_fd"' in line]
                assert injected and all(record['backend_port'] == backend_port for record in injected)
                for pid in (proc.pid, broker, stock):
                    fields = dict(line.split(':', 1) for line in Path('/proc/%d/status' % pid).read_text().splitlines() if ':' in line)
                    assert set(fields['Uid'].split()) == {'10001'}
                    assert int(fields['CapEff'].strip(), 16) == 0 and fields['NoNewPrivs'].strip() == '1'
                if case in ('term', 'int'):
                    proc.send_signal(signal.SIGTERM if case == 'term' else signal.SIGINT)
                else:
                    os.kill(stock if case == 'backend-kill' else broker, signal.SIGKILL)
                code = proc.wait(timeout=8)
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline and (running(stock) or running(broker)):
                    time.sleep(.02)
                with socket.socket() as check:
                    check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    check.bind(('127.0.0.1', front_port))
                # Xray creates an access log unknown to the router. It must be
                # preserved, while known private config and socket are removed.
                remaining = sorted(f.name for f in runtime.iterdir()) if runtime.exists() else []
                row = {'case': case, 'exit_code': code, 'seconds': time.monotonic() - started,
                       'payload_verified': True, 'original_ip_present': True,
                       'stock_sha256': observed_stock, 'uid_caps_nnp_verified': True,
                       'server_fixture_sha256': hashlib.sha256(fixture_path.read_bytes()).hexdigest(),
                       'native_injection_verified': True,
                       'broker_running': running(broker), 'stock_running': running(stock),
                       'listener_released': True, 'remaining_paths': remaining,
                       'runtime_directory': str(runtime)}
                row['passed'] = (code == 0 if case in ('term', 'int') else code != 0) and not row['broker_running'] and not row['stock_running'] and remaining == ['access.log']
                rows.append(row)
                (a.output / 'results.json').write_text(json.dumps(rows, indent=2))
                print(json.dumps(row), flush=True)
            finally:
                if connection:
                    connection.close()
                for child_proc in (client_proc, proc):
                    if child_proc.poll() is None:
                        child_proc.kill()
                    child_proc.wait(timeout=5)
                for pid in (broker, stock):
                    if pid and running(pid):
                        os.kill(pid, signal.SIGKILL)
    terminal = {'complete': True, 'cases': len(rows), 'all_checks_passed': all(row['passed'] for row in rows),
                'hashes': hashes, 'protocol': 'trojan/tcp/tls',
                'source_integration_only': True, 'capacity_or_reload_qualified': False}
    (a.output / 'terminal.json').write_text(json.dumps(terminal, indent=2))
    print(json.dumps(terminal), flush=True)
    assert terminal['all_checks_passed']
finally:
    finished.set()
    thread.join(timeout=1)
    origin.close()
