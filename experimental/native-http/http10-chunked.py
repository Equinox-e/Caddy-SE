"""Real-body differential HTTP/1.0 chunked-origin downgrade probe."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
import threading
import time

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--native', type=Path, required=True)
p.add_argument('--control', type=Path, required=True)
p.add_argument('--output', type=Path, required=True)
a = p.parse_args()
a.output.mkdir(exist_ok=False)
cases = [dict(name='empty', size=0), dict(name='small', size=17),
         dict(name='large', size=32771), dict(name='trailers', size=12345, trailers=True),
         dict(name='fragmented', size=509, fragmented=True),
         dict(name='keepalive-request', size=509, keepalive=True),
         dict(name='head', size=17, head=True),
         dict(name='backpressure', size=4 * 1024 * 1024 + 31, slow=True)]


def payload(size):
    return bytes(range(251)) * (size // 251) + bytes(range(size % 251))


class Origin(socketserver.BaseRequestHandler):
    def handle(self):
        f = self.request.makefile('rb')
        try:
            request = f.readline().decode().split()
            if len(request) != 3:
                return
            while f.readline() not in (b'\r\n', b''):
                pass
            case = next(x for x in cases if '/' + x['name'] == request[1])
            header = b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Type: application/octet-stream\r\n'
            if case.get('trailers'):
                header += b'Trailer: X-Final\r\n'
            self.request.sendall(header + b'\r\n')
            if case.get('head'):
                return
            body = payload(case['size'])
            for pos in range(0, len(body), 4093):
                chunk = body[pos:pos + 4093]
                wire = ('%x;test=yes\r\n' % len(chunk)).encode() + chunk + b'\r\n'
                if case.get('fragmented'):
                    for byte in wire:
                        self.request.sendall(bytes([byte]))
                else:
                    self.request.sendall(wire)
            self.request.sendall(b'0\r\n' + (b'X-Final: done\r\n' if case.get('trailers') else b'') + b'\r\n')
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            f.close()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


origin = Server(('127.0.0.1', 29581), Origin)
thread = threading.Thread(target=origin.serve_forever, daemon=True)
thread.start()
config = {'admin': {'disabled': True}, 'apps': {'http': {'servers': {'probe': {
    'listen': ['127.0.0.1:29580'], 'routes': [{'handle': [{'handler': 'reverse_proxy',
    'upstreams': [{'dial': '127.0.0.1:29581'}]}]}]}}}}}
cp = a.output / 'caddy.json'
cp.write_text(json.dumps(config))
rows = []
try:
    for variant, command in [('caddy', [str(a.control.resolve()), 'run', '--config', str(cp.resolve())]),
                             ('native', [str(a.native.resolve()), '29580', '127.0.0.1', '29581'])]:
        with (a.output / (variant + '.log')).open('w') as log:
            proc = subprocess.Popen(command, stdout=log, stderr=log,
                                    env=dict(os.environ, ASAN_OPTIONS='detect_leaks=1:abort_on_error=1',
                                             XDG_CONFIG_HOME=str(a.output.resolve() / 'config'),
                                             XDG_DATA_HOME=str(a.output.resolve() / 'data')))
            try:
                deadline = time.monotonic() + 15
                while True:
                    assert proc.poll() is None, 'Proxy exited before readiness'
                    try:
                        with socket.create_connection(('127.0.0.1', 29580), timeout=.2):
                            break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(.05)
                for case in cases:
                    raw = bytearray()
                    error = None
                    eof = False
                    with socket.create_connection(('127.0.0.1', 29580), timeout=8) as conn:
                        conn.sendall((('HEAD' if case.get('head') else 'GET') + ' /' + case['name'] +
                                      ' HTTP/1.0\r\nHost: client.example\r\nAccept-Encoding: identity\r\n' +
                                      ('Connection: keep-alive\r\n' if case.get('keepalive') else '') + '\r\n').encode())
                        try:
                            if case.get('slow'):
                                time.sleep(.15)
                            while True:
                                part = conn.recv(4096)
                                if not part:
                                    eof = True
                                    break
                                raw.extend(part)
                        except (OSError, TimeoutError) as exc:
                            error = type(exc).__name__
                    header, separator, body = bytes(raw).partition(b'\r\n\r\n')
                    fields = {}
                    for line in header.split(b'\r\n')[1:]:
                        name, colon, value = line.partition(b':')
                        if colon:
                            fields.setdefault(name.decode().lower(), []).append(value.strip().decode())
                    expected = b'' if case.get('head') else payload(case['size'])
                    row = {'variant': variant, 'case': case['name'], 'status_line': header.split(b'\r\n')[0].decode(),
                           'headers': fields, 'body_bytes': len(body), 'body_sha256': hashlib.sha256(body).hexdigest(),
                           'expected_sha256': hashlib.sha256(expected).hexdigest(), 'eof': eof, 'error': error,
                           'passed': bool(separator) and header.startswith(b'HTTP/1.0 200 ') and body == expected and eof and
                                     not error and 'transfer-encoding' not in fields}
                    rows.append(row)
                    (a.output / 'progress.json').write_text(json.dumps(rows, indent=2))
            finally:
                proc.terminate()
                code = proc.wait(timeout=8)
            if variant == 'native':
                assert code == 0 and not (a.output / 'native.log').read_text()
finally:
    origin.shutdown()
    origin.server_close()
    thread.join()
(a.output / 'results.json').write_text(json.dumps(rows, indent=2))
terminal = {'complete': True, 'cases_per_variant': len(cases),
            'control_passed': sum(r['passed'] for r in rows if r['variant'] == 'caddy'),
            'native_passed': sum(r['passed'] for r in rows if r['variant'] == 'native'),
            'all_checks_passed': all(r['passed'] for r in rows), 'performance_qualified': False}
comparisons = []
for case in cases:
    group = {r['variant']: r for r in rows if r['case'] == case['name']}
    keys = ('status_line', 'body_bytes', 'body_sha256', 'eof', 'error')
    equal = all(group['caddy'][key] == group['native'][key] for key in keys)
    for name in ('content-length', 'transfer-encoding', 'trailer', 'connection'):
        equal = equal and group['caddy']['headers'].get(name) == group['native']['headers'].get(name)
    comparisons.append({'case': case['name'], 'equal': equal})
terminal['comparisons'] = comparisons
terminal['all_checks_passed'] = terminal['all_checks_passed'] and all(x['equal'] for x in comparisons)
(a.output / 'terminal.json').write_text(json.dumps(terminal, indent=2))
print(json.dumps(terminal), flush=True)
assert terminal['all_checks_passed']
