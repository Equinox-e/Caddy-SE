"""Observe response buffering against full Caddy; never a throughput benchmark."""
import argparse
import hashlib
import http.client
import http.server
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time

p = argparse.ArgumentParser()
p.add_argument('--control', required=True)
p.add_argument('--candidate', required=True)
p.add_argument('--output', type=Path, required=True)
p.add_argument('--check', action='store_true')
p.add_argument('--trace-native', action='store_true', help='Linux strace sendto evidence; excluded from timed benchmarks')
a = p.parse_args()
a.output.mkdir(exist_ok=False)
sent, release = threading.Event(), threading.Event()


class Origin(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/prefix':
            self.send_response(200)
            self.send_header('Content-Length', '5')
            self.end_headers()
            self.wfile.write(b'FIRST')
            return
        _, kind, size = self.path.split('/')
        size = int(size)
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream' if kind == 'sse' else 'application/octet-stream')
        self.send_header('Transfer-Encoding' if kind == 'chunked' else 'Content-Length', 'chunked' if kind == 'chunked' else str(size + 1))
        self.end_headers()
        self.wfile.write((('%x\r\n' % size).encode() + b'X' * size + b'\r\n') if kind == 'chunked' else b'X' * size)
        self.wfile.flush()
        sent.set()
        assert release.wait(5), 'Origin release timeout'
        self.wfile.write(b'1\r\nY\r\n0\r\n\r\n' if kind == 'chunked' else b'Y')


origin = http.server.ThreadingHTTPServer(('127.0.0.1', 29481), Origin)
threading.Thread(target=origin.serve_forever, daemon=True).start()
rows = []
try:
    for name, binary in [('caddy', a.control), ('native', a.candidate)]:
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp) / 'caddy.json'
            config.write_text(json.dumps({'admin': {'disabled': True}, 'apps': {'http': {'servers': {'test': {'listen': ['127.0.0.1:29480'], 'routes': [{'handle': [{'handler': 'reverse_proxy', 'upstreams': [{'dial': '127.0.0.1:29481'}]}]}]}}}}}))
            command = [binary, 'run', '--config', str(config)] if name == 'caddy' else [binary, '29480', '127.0.0.1', '29481']
            with (a.output / (name + '.log')).open('w') as log:
                process = subprocess.Popen(command, stdout=log, stderr=log, env=dict(os.environ, ASAN_OPTIONS='detect_leaks=1:abort_on_error=1', XDG_CONFIG_HOME=temp + '/config', XDG_DATA_HOME=temp + '/data'))
                tracer = None
                try:
                    time.sleep(.5)
                    assert process.poll() is None
                    trace_path = a.output / 'native-sendto.trace'
                    if name == 'native' and a.trace_native:
                        tracer = subprocess.Popen(['strace', '-qq', '-s', '128', '-e', 'trace=sendto', '-o', str(trace_path), '-p', str(process.pid)], stdout=log, stderr=log)
                        time.sleep(.2)
                        assert tracer.poll() is None
                    for kind, size, prefix in [('fixed', n, False) for n in (1, 1024, 2048, 4096, 8192)] + [('sse', 1, False), ('chunked', 1, False), ('fixed', 1, True)]:
                        trace_start = trace_path.stat().st_size if tracer else 0
                        sent.clear()
                        release.clear()
                        with socket.create_connection(('127.0.0.1', 29480), timeout=5) as client:
                            request = b'GET /prefix HTTP/1.1\r\nHost: test\r\nAccept-Encoding: identity\r\n\r\n' if prefix else b''
                            request += ('GET /%s/%d HTTP/1.1\r\nHost: test\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n' % (kind, size)).encode()
                            client.sendall(request)
                            assert sent.wait(3)
                            def cpu_ticks():
                                fields = Path('/proc/%d/stat' % process.pid).read_text().rsplit(')', 1)[1].split()
                                return int(fields[11]) + int(fields[12])
                            ticks_before = cpu_ticks()
                            client.settimeout(.15)
                            early = b''
                            try:
                                while data := client.recv(65536):
                                    early += data
                            except socket.timeout:
                                pass
                            finally:
                                release.set()
                            held_cpu_seconds = (cpu_ticks() - ticks_before) / os.sysconf('SC_CLK_TCK')
                            client.settimeout(5)
                            raw = early
                            while data := client.recv(65536):
                                raw += data
                        file = io.BytesIO(raw)
                        responses = []
                        for _ in range(2 if prefix else 1):
                            response = http.client.HTTPResponse(type('Replay', (), {'makefile': lambda self, *args: file})())
                            response.begin()
                            # A known length keeps the shared reader open between replies.
                            if response.chunked:
                                body = response.read()
                            else:
                                body = file.read(response.length)
                            assert response.status == 200
                            responses.append(body)
                            response.fp = None
                        assert responses == ([b'FIRST'] if prefix else []) + [b'X' * size + b'Y']
                        # Preserve exact early wire bytes to distinguish header/body/prefix.
                        row = {'variant': name, 'kind': kind, 'first_body_bytes': size, 'pipeline_prefix': prefix, 'early_wire_hex': early.hex(), 'early_wire_bytes': len(early), 'held_cpu_seconds': held_cpu_seconds, 'complete_wire_sha256': hashlib.sha256(raw).hexdigest(), 'payload_ok': True}
                        row['policy_ok'] = ((b'FIRST' in early and early.count(b'HTTP/1.1') == 1) if prefix else bool(early) if kind != 'fixed' or size >= 4096 else not early) and held_cpu_seconds < .1
                        if tracer:
                            time.sleep(.02)
                            row['sendto_trace'] = trace_path.read_text()[trace_start:]
                        rows.append(row)
                        (a.output / 'results.json').write_text(json.dumps(rows, indent=2))
                finally:
                    release.set()
                    process.terminate()
                    code = process.wait(timeout=8)
                    if tracer:
                        assert tracer.wait(timeout=8) == 0
                if name == 'native':
                    assert code == 0 and not (a.output / 'native.log').read_text()
finally:
    release.set()
    origin.shutdown()
    origin.server_close()
terminal = {'complete': True, 'cases_per_variant': 8, 'all_policy_checks_passed': all(r['policy_ok'] for r in rows), 'sanitizer_output': False}
(a.output / 'terminal.json').write_text(json.dumps(terminal, indent=2))
print(json.dumps([ {k: v for k, v in r.items() if k not in ('early_wire_hex', 'complete_wire_sha256')} for r in rows], indent=2))
if a.check:
    assert terminal['all_policy_checks_passed'], 'Response buffering policy differs'
