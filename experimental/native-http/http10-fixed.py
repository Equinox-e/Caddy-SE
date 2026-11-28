"""Differential HTTP/1.0 fixed-length lifecycle probe; not full HTTP1.0 support."""
import argparse
import http.client
import http.server
import json
import os
from pathlib import Path
import socket
import subprocess
import threading
import time

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--native', type=Path, required=True)
parser.add_argument('--control', type=Path, required=True)
parser.add_argument('--output', type=Path, required=True)
args = parser.parse_args()
args.output.mkdir(exist_ok=False)


class Origin(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def answer(self):
        data = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        body = json.dumps({'method': self.command, 'body': data.decode(),
                           'host': self.headers.get('Host'), 'version': self.request_version,
                           'via': self.headers.get('Via')}, sort_keys=True).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    do_GET = do_POST = do_HEAD = answer


origin = http.server.ThreadingHTTPServer(('127.0.0.1', 29481), Origin)
thread = threading.Thread(target=origin.serve_forever, daemon=True)
thread.start()
config = {'admin': {'disabled': True}, 'apps': {'http': {'servers': {'probe': {
    'listen': ['127.0.0.1:29480'], 'routes': [{'handle': [{'handler': 'reverse_proxy',
                                                         'upstreams': [{'dial': '127.0.0.1:29481'}]}]}]}}}}}
config_path = args.output / 'caddy.json'
config_path.write_text(json.dumps(config))
results = []
try:
    for variant, command in [('caddy', [str(args.control.resolve()), 'run', '--config', str(config_path.resolve())]),
                             ('native', [str(args.native.resolve()), '29480', '127.0.0.1', '29481'])]:
        with (args.output / (variant + '.log')).open('w') as log:
            proc = subprocess.Popen(command, stdout=log, stderr=log,
                                    env=dict(os.environ, ASAN_OPTIONS='detect_leaks=1:abort_on_error=1',
                                             XDG_CONFIG_HOME=str(args.output.resolve() / 'config'),
                                             XDG_DATA_HOME=str(args.output.resolve() / 'data')))
            try:
                time.sleep(.5)
                assert proc.poll() is None
                for method in ('GET', 'POST', 'HEAD'):
                    for keepalive in (False, True):
                        values = []
                        with socket.create_connection(('127.0.0.1', 29480), timeout=3) as conn:
                            file = conn.makefile('rb')
                            for index in range(2 if keepalive else 1):
                                body = b'payload' if method == 'POST' else b''
                                request = (method + ' /fixed HTTP/1.0\r\nHost: client.example\r\nAccept-Encoding: identity\r\n' +
                                           ('Connection: keep-alive\r\n' if keepalive else '') +
                                           'Content-Length: %d\r\n\r\n' % len(body)).encode() + body
                                conn.sendall(request)
                                response = http.client.HTTPResponse(conn, method=method)
                                response.fp = file
                                response.begin()
                                length = int(response.getheader('Content-Length'))
                                data = file.read(length) if method != 'HEAD' else b''
                                values.append({'status': response.status, 'version': response.version,
                                               'connection': response.getheader('Connection'),
                                               'length': length, 'payload': json.loads(data) if data else None})
                                response.fp = None
                            if not keepalive:
                                assert file.read(1) == b'', 'Default HTTP1.0 connection not closed'
                            file.close()
                        results.append({'variant': variant, 'method': method, 'keepalive': keepalive, 'values': values})
            finally:
                proc.terminate()
                code = proc.wait(timeout=8)
            if variant == 'native':
                assert code == 0 and not (args.output / 'native.log').read_text()
finally:
    origin.shutdown()
    origin.server_close()
    thread.join()
(args.output / 'results.json').write_text(json.dumps(results, indent=2))
comparisons = []
for method in ('GET', 'POST', 'HEAD'):
    for keepalive in (False, True):
        group = {r['variant']: r['values'] for r in results if r['method'] == method and r['keepalive'] == keepalive}
        comparisons.append({'method': method, 'keepalive': keepalive, 'equal': group['caddy'] == group['native']})
terminal = {'complete': True, 'cases': len(comparisons), 'all_checks_passed': all(r['equal'] for r in comparisons),
            'comparisons': comparisons, 'full_http10_qualified': False, 'performance_qualified': False}
(args.output / 'terminal.json').write_text(json.dumps(terminal, indent=2))
print(json.dumps(terminal), flush=True)
assert terminal['all_checks_passed']
