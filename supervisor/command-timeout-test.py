"""Isolated Linux root-run check of the managed vpn command's matching timeout.

Uses unchanged stock Xray and adjacent default helpers; not a performance test.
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
for name in ('caddy', 'xray', 'output'):
    p.add_argument('--' + name, type=Path, required=True)
a = p.parse_args()
assert os.geteuid() == 0
a.output.mkdir(exist_ok=False)
a.output.chmod(0o755)
expected_stock = '8ef87ac07f95617e094b8e9302ea3e0c2d0edaa7045d57b455fdee28b3c9e41e'
assert hashlib.sha256(a.xray.read_bytes()).hexdigest() == expected_stock
router = a.caddy.resolve().parent / 'native-router'
expected_router = hashlib.sha256(router.read_bytes()).hexdigest()

def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]

rows = []
for name, configured, seconds in [('numeric', 120000000, .12), ('string', '650ms', .65),
                                   ('default', None, 3.0), ('oversized-tmpdir', '120ms', .12)]:
    directory = a.output / name
    directory.mkdir()
    # Keep actual Unix inbox paths below Linux's 108-byte sockaddr_un limit.
    if name == 'oversized-tmpdir':
        temporary = directory / ('p' * 120)
        temporary.mkdir(mode=0o700)
    else:
        temporary = Path(tempfile.mkdtemp(prefix='bedolaga-command-'))
    os.chown(temporary, 10001, 10001)
    port, backend_port = free_port(), free_port()
    server = {'listen': ['127.0.0.1:%d' % port], 'routes': [
        {'match': [{'tls': {'sni': ['client.example']}}], 'handle': [
            {'handler': 'proxy', 'proxy_protocol': 'v2',
             'upstreams': [{'dial': ['127.0.0.1:%d' % backend_port]}]}]},
        {'handle': [{'handler': 'close'}]}]}
    if configured is not None:
        server['matching_timeout'] = configured
    caddy = {'admin': {'disabled': True}, 'logging': {'logs': {'default': {'level': 'ERROR'}}},
             'apps': {'layer4': {'servers': {'vpn': server}}}}
    xray = {'log': {'loglevel': 'error'}, 'inbounds': [
        {'listen': '127.0.0.1', 'port': backend_port, 'protocol': 'vless',
         'settings': {'decryption': 'none', 'clients': [{'id': '11111111-1111-4111-8111-111111111111'}]},
         'streamSettings': {'network': 'tcp', 'sockopt': {'acceptProxyProtocol': True}}}],
        'outbounds': [{'protocol': 'blackhole'}]}
    originals = {}
    for filename, value in [('caddy.json', caddy), ('xray.json', xray)]:
        f = directory / filename
        f.write_text(json.dumps(value))
        f.chmod(0o600)
        os.chown(f, 10001, 10001)
        originals[filename] = hashlib.sha256(f.read_bytes()).hexdigest()

    def setup():
        os.setgroups([])
        os.setgid(10001)
        os.setuid(10001)

    environment = os.environ.copy()
    assert not any(k in environment for k in ['GOGC', 'GOMEMLIMIT', 'CADDY_KERNEL_PEEK'])
    environment['TMPDIR'] = str(temporary.resolve())
    log_path = directory / 'command.log'
    with log_path.open('w') as log:
        proc = subprocess.Popen([str(a.caddy.resolve()), 'vpn', '--config', str(directory / 'caddy.json'),
                                 '--xray-config', str(directory / 'xray.json'), '--xray', str(a.xray.resolve())],
                                env=environment, preexec_fn=setup, stdout=log, stderr=log)
        try:
            if name == 'oversized-tmpdir':
                assert proc.wait(timeout=3) != 0
                assert 'runtime directory too long' in log_path.read_text()
                assert '"native_frontend_pid"' not in log_path.read_text()
                assert list(temporary.iterdir()) == []
                temporary.rmdir()
                assert originals == {n: hashlib.sha256((directory / n).read_bytes()).hexdigest() for n in originals}
                rows.append({'case': name, 'rejected_before_application_startup': True,
                             'input_files_unchanged': True, 'private_runtime_removed': True, 'passed': True})
                (a.output / 'results.json').write_text(json.dumps(rows, indent=2))
                print(json.dumps(rows[-1]), flush=True)
                continue
            deadline = time.monotonic() + 8
            while '"native_frontend_pid"' not in log_path.read_text():
                assert proc.poll() is None, (proc.poll(), log_path.read_text())
                assert time.monotonic() < deadline, 'Native command readiness timeout'
                time.sleep(.01)
            observed_router = hashlib.sha256(Path('/proc/%d/exe' % proc.pid).read_bytes()).hexdigest()
            assert observed_router == expected_router, 'Resident frontend must be the native executable'
            runtime_dirs = list(temporary.iterdir())
            assert len(runtime_dirs) == 1
            header = (runtime_dirs[0] / 'front.routes').read_text().splitlines()[0]
            expected_header = 'BDFR3 %d %d 3' % (proc.pid, int(seconds * 1e9))
            assert header == expected_header, (header, expected_header)
            with socket.create_connection(('127.0.0.1', port), timeout=5) as probe:
                start = time.monotonic()
                probe.settimeout(seconds + 1)
                assert probe.recv(1) == b''
                elapsed = time.monotonic() - start
                assert seconds * .75 <= elapsed < seconds + .5, elapsed
            proc.send_signal(signal.SIGTERM)
            assert proc.wait(timeout=6) == 0, log_path.read_text()
            assert list(temporary.iterdir()) == [], 'Managed runtime left private files'
            temporary.rmdir()
            assert originals == {n: hashlib.sha256((directory / n).read_bytes()).hexdigest() for n in originals}
            row = {'case': name, 'timeout_seconds': seconds, 'elapsed_seconds': elapsed,
                   'plan_header': header, 'router_sha256': observed_router,
                   'default_helpers_used': True, 'input_files_unchanged': True,
                   'private_runtime_removed': True, 'passed': True}
            rows.append(row)
            (a.output / 'results.json').write_text(json.dumps(rows, indent=2))
            print(json.dumps(row), flush=True)
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=6)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
terminal = {'complete': True, 'cases': len(rows), 'all_checks_passed': all(r['passed'] for r in rows),
            'caddy_sha256': hashlib.sha256(a.caddy.read_bytes()).hexdigest(),
            'router_sha256': expected_router, 'stock_sha256': expected_stock,
            'performance_qualified': False}
(a.output / 'terminal.json').write_text(json.dumps(terminal, indent=2))
print(json.dumps(terminal), flush=True)
