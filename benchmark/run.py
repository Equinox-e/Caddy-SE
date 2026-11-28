#!/usr/bin/env python3
"""Compare Caddy SE and nginx in private Docker network namespaces on Linux."""
import argparse
from contextlib import ExitStack
from hashlib import file_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import time


HERE = Path(__file__).resolve().parent
NGINX = 'nginx@sha256:5cb45c65713151f856f6b64f6a9b6a96b74d6a10709a7aa18919a444fd00bffa'
PROFILES = {100: 1024, 700: 524288, 6000: 1024}


def command(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, text=True, **kwargs)


def output(*args):
    return command(*args, stdout=subprocess.PIPE).stdout.strip()


def stop(process):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=6)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def wait_for(test, process=None):
    limit = time.monotonic() + 15
    while time.monotonic() < limit:
        if process is not None and process.poll() is not None:
            raise RuntimeError(f'Fixture exited: {process.args}')
        if test():
            return
        time.sleep(.05)
    raise TimeoutError('Private fixture did not start')


def socket_ready(port):
    try:
        with socket.create_connection(('127.0.0.6' if port == 22002 else '127.0.0.1', port), timeout=.1):
            return True
    except OSError:
        return False


def cpu_stats(cgroup):
    return {key: int(value) for key, value in
            (line.split() for line in (cgroup / 'cpu.stat').read_text().splitlines())}


def measure(cgroup, stage, dist, variant, rate, size, seconds, origin_cpus, client_cpus):
    if socket_ready(22002) is False:
        wait_for(lambda: socket_ready(22002))
    token = secrets.token_hex(24)
    collected = {}
    before = {}
    env = dict(os.environ, GOMAXPROCS='2', HTTP_WINDOW_TOKEN=token)
    origin = stage / 'origin.sock'
    address = 'unix/' + str(origin) if variant == 'caddy-se' else '127.0.0.1:22019'
    with ExitStack() as stack:
        peak_fd = os.open(cgroup / 'memory.peak', os.O_RDWR | os.O_CLOEXEC)
        stack.callback(os.close, peak_fd)
        source = subprocess.Popen(['taskset', '-c', origin_cpus, str(dist / 'origin-transport'),
            '-mode', 'origin', '-addr', address, '-response-bytes', str(size)], env=env, stdout=sys.stderr)
        stack.callback(stop, source)
        wait_for(origin.is_socket if variant == 'caddy-se' else lambda: socket_ready(22019), source)
        if variant == 'caddy-se':
            origin.chmod(0o777)

        class ResourceWindow(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.headers.get('Authorization') != 'Bearer ' + token:
                    self.send_error(403)
                    return
                phase = self.path.removeprefix('/')
                if phase == 'begin' and not before:
                    os.write(peak_fd, b'0')
                    before.update(cpu_stats(cgroup))
                elif phase == 'end' and before and not collected:
                    after = cpu_stats(cgroup)
                    os.lseek(peak_fd, 0, os.SEEK_SET)
                    collected.update(cpu_seconds=(after['usage_usec'] - before['usage_usec'])/1e6,
                        peak_memory_mib=int(os.read(peak_fd, 64))/2**20,
                        throttled_usec=after.get('throttled_usec',0)-before.get('throttled_usec',0))
                else:
                    self.send_error(409)
                    return
                body = json.dumps(dict(ok=True, phase=phase, window=collected)).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        with HTTPServer(('127.0.0.1', 0), ResourceWindow) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                count = str(rate * seconds)
                client = subprocess.run(['taskset', '-c', client_cpus, str(dist/'https-load'),
                    '-url', 'https://127.0.0.6:22002/', '-response-bytes', str(size), '-requests', count,
                    '-rate', str(rate), '-concurrency', '64', '-warmup', '64', '-reuse-body-buffer',
                    '-kernel-pacing', '-fixed-connections', '-fixed-ca-file', str(stage/'cert.pem'),
                    '-window-control', f'http://127.0.0.1:{server.server_port}'], env=env,
                    text=True, stdout=subprocess.PIPE, check=True, timeout=seconds + 45)
                report = json.loads(client.stdout)
                if not collected or report['requests'] != int(count) or report['response_bytes'] != size:
                    raise RuntimeError('Incomplete measurement')
                errors = ('errors', 'fetch_errors', 'body_errors', 'payload_errors', 'status_errors')
                if any(report[k] for k in errors) or report['fixed_tcp_connections'] != 64:
                    raise RuntimeError(f'Request integrity failed: {report}')
                print(json.dumps({**report, **collected}))
            finally:
                server.shutdown()
                thread.join()


def window(args, stage, label, rate, proxy, origin, client, coordinator):
    nginx = label == 'nginx'
    if nginx:
        config = (HERE/'nginx.conf').read_text().replace('@CPU_MASKS@', ' '.join(f'{1<<core:b}' for core in proxy))
        (stage/'nginx.conf').write_text(config)
    name = 'caddy-se-bench-' + secrets.token_hex(6)
    image = args.nginx_image if nginx else args.se_image
    launch = ['--entrypoint', '/usr/sbin/nginx', image, '-c', '/bench/nginx.conf'] if nginx else [image]
    cid = output('docker', 'run', '-d', '--name', name, '--label', 'org.caddy-se.benchmark=true',
        '--network', 'none', '--cpuset-cpus', ','.join(map(str,proxy)), '--cpus', '2', '--cpu-shares', '2',
        '--memory', '256m', '--memory-swap', '256m', '--read-only', '--tmpfs', '/tmp:rw,size=32m,mode=1777',
        '--pids-limit', '64', '--user', '10001:10001', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
        '--mount', f'type=bind,src={stage},dst=/bench,readonly', *launch)
    try:
        pid = int(output('docker','inspect','--format','{{.State.Pid}}',cid))
        if not pid:
            raise RuntimeError('Proxy exited at startup')
        line, = [row for row in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if row.startswith('0::/')]
        cgroup = Path('/sys/fs/cgroup') / line[4:]
        if (cgroup/'memory.max').read_text().strip() != '268435456' or (cgroup/'cpu.max').read_text().split() != ['200000','100000']:
            raise RuntimeError('Docker did not apply the requested cgroup limits')
        if not (cgroup/'memory.peak').is_file():
            raise RuntimeError('A cgroup v2 kernel with resettable memory.peak is required')
        return json.loads(output('nsenter','--target',pid,'--net','--','taskset','-c',coordinator,
            sys.executable, Path(__file__).resolve(), '--measure', cgroup, stage, args.artifacts,
            label, rate, PROFILES[rate], args.seconds, origin, client))
    except Exception:
        subprocess.run(['docker','logs','--tail','40',cid],stdout=sys.stderr,check=False)
        raise
    finally:
        command('docker','rm','-f',cid,stdout=subprocess.DEVNULL)


def publish(path, data):
    temp = path.with_suffix(path.suffix+'.tmp')
    temp.write_text(json.dumps(data, indent=2)+'\n')
    temp.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifacts', type=Path, required=True, help='directory extracted from the Linux release')
    parser.add_argument('--asset-manifest', type=Path, default=HERE.parent/'results/release-provenance.json',
                        help='checksum manifest, including one produced by benchmark/build.py')
    parser.add_argument('--output', type=Path, default=Path('local-results.json'))
    parser.add_argument('--rates', type=int, nargs='+', choices=tuple(PROFILES), default=list(PROFILES))
    parser.add_argument('--seconds', type=int, default=20)
    parser.add_argument('--cpus', type=int, nargs=8, help='eight allowed logical CPUs, in role order')
    parser.add_argument('--nginx-image', default=NGINX)
    parser.add_argument('--se-image', help='use a prebuilt local test image')
    parser.add_argument('--smoke', action='store_true', help='four short windows with overlapping CPU roles')
    args = parser.parse_args()
    if sys.platform != 'linux' or platform.machine() != 'x86_64' or os.geteuid() != 0:
        parser.error('run with sudo on x86_64 Linux')
    if not 1 <= args.seconds <= 600 or len(args.rates) != len(set(args.rates)):
        parser.error('use unique rates and windows from 1 to 600 seconds')
    args.artifacts = args.artifacts.resolve()
    allowed = sorted(os.sched_getaffinity(0))
    if args.smoke:
        if len(allowed) < 2:
            parser.error('smoke testing requires two CPUs')
        proxy = allowed[:2]
        origin = client = coordinator = str(allowed[min(2,len(allowed)-1)])
        args.rates, args.seconds = [100], 2
    else:
        selected = args.cpus if args.cpus else allowed[:8]
        if len(set(selected)) != 8 or not set(selected) <= set(allowed):
            parser.error('select eight distinct CPUs allowed to this process')
        proxy, origin, client, coordinator = selected[:2], ','.join(map(str,selected[2:4])), ','.join(map(str,selected[4:6])), str(selected[6])
    provenance = json.loads(args.asset_manifest.read_text())['assets']
    if set(provenance) != {'caddy-se-worker','https-load','origin-transport'}:
        parser.error('manifest must cover the three benchmark executables')
    for name, pin in provenance.items():
        with (args.artifacts/name).open('rb') as stream:
            if file_digest(stream,'sha256').hexdigest()!=pin['sha256']:
                raise RuntimeError(f'Asset checksum mismatch: {name}')
    command('docker','version','--format','{{.Server.Version}}',stdout=subprocess.DEVNULL)
    if not args.se_image:
        args.se_image = 'caddy-se-bench:' + provenance['caddy-se-worker']['sha256'][:12]
        with tempfile.TemporaryDirectory(prefix='caddy-se-build-') as path:
            context=Path(path)
            for source,name in ((HERE/'Dockerfile.release','Dockerfile'),(HERE/'worker-launcher.py','worker-launcher.py'),
                                (args.artifacts/'caddy-se-worker','caddy-se-worker')):
                shutil.copyfile(source,context/name)
            command('docker','build','--tag',args.se_image,context)
    data = dict(schema=1, scope='portable HTTP-only loopback', smoke=args.smoke,
        kernel=platform.release(), proxy_cpus=proxy, origin_cpus=origin, client_cpus=client,
        coordinator_cpu=coordinator, nginx_image=args.nginx_image, se_image=args.se_image, windows=[])
    if args.output.exists():
        parser.error('choose a new --output path to keep the previous results')
    with tempfile.TemporaryDirectory(prefix='caddy-se-run-') as path:
        for rate in args.rates:
            for position, label in enumerate(('nginx','caddy-se','caddy-se','nginx'),1):
                stage = Path(path)/f'{rate}-{position}'
                stage.mkdir(mode=0o755)
                command('openssl','req','-x509','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256','-nodes',
                    '-days','1','-subj','/CN=127.0.0.6','-addext','subjectAltName=IP:127.0.0.6',
                    '-keyout',stage/'key.pem','-out',stage/'cert.pem',stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                (stage/'key.pem').chmod(0o444)
                row = window(args, stage, label, rate, proxy, origin, client, coordinator)
                data['windows'].append(dict(rate=rate, position=position, proxy=label, **row))
                publish(args.output, data)
                print(f'{rate:>5} {label:>8}  CPU {row["cpu_seconds"]:.3f} s  '
                      f'peak {row["peak_memory_mib"]:.2f} MiB  p99 {row["scheduled_p99_ms"]:.3f} ms', flush=True)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--measure']:
        cgroup, stage, dist, variant, rate, size, seconds, origin, client = sys.argv[2:]
        measure(Path(cgroup), Path(stage), Path(dist), variant, int(rate), int(size), int(seconds), origin, client)
    else:
        signal.signal(signal.SIGTERM, lambda _sig, _frame: sys.exit(143))
        main()
