#!/usr/bin/env python3
"""Compare Caddy SE and nginx in private Docker network namespaces on Linux."""
import argparse
from contextlib import ExitStack
from hashlib import file_digest
import gzip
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
import uuid


HERE = Path(__file__).resolve().parent
NGINX = 'nginx@sha256:5cb45c65713151f856f6b64f6a9b6a96b74d6a10709a7aa18919a444fd00bffa'
PROFILES = {100: 1024, 150: 524288, 200: 524288, 400: 524288, 500: 524288, 700: 524288, 6000: 1024}
DEFAULT_RATES = (100, 700, 6000)
NATIVE_H2 = 'native-proxy-h2'
H2_ORIGIN = 'proxy-h2-h2c'
XRAY_GRPC = 'grpc-xray'
WORKLOADS = ('r1811', 'static-h1', 'static-h2', 'proxy-h1', 'proxy-h2', NATIVE_H2, H2_ORIGIN, XRAY_GRPC)
H2_CONNECTIONS = 8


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


def socket_ready(port, host='127.0.0.1'):
    try:
        with socket.create_connection((host, port), timeout=.1):
            return True
    except OSError:
        return False


def cpu_stats(cgroup):
    return {key: int(value) for key, value in
            (line.split() for line in (cgroup / 'cpu.stat').read_text().splitlines())}


def page_faults(cgroup):
    return next(int(line.split()[1]) for line in (cgroup / 'memory.stat').read_text().splitlines()
                if line.startswith('pgfault '))


def write_proxy_config(stage, workload, nginx, proxy, size, requests, front='127.0.0.6', native_relay=False,
                       unix_backend=False):
    static = workload.startswith('static-')
    h2 = workload.endswith('-h2') or workload in (H2_ORIGIN, XRAY_GRPC)
    if static:
        payload = stage/'payload.bin'
        payload.write_bytes(b'b' * size)
        payload.chmod(0o444)
    if nginx:
        config = (HERE/'nginx.conf').read_text().replace('@CPU_MASKS@', ' '.join(f'{1<<core:b}' for core in proxy))
        protocol = 'http2 on;' if h2 else 'ssl_conf_command Ciphersuites TLS_CHACHA20_POLY1305_SHA256;'
        keepalive_requests = max(16000, requests + 128) if workload != 'r1811' else 16000
        static_location = '''location = /payload.bin {
            root /bench;
            sendfile on;
        }''' if static else ''
        config = (config.replace('@PROTOCOL_OPTIONS@', protocol)
            .replace('@KEEPALIVE_REQUESTS@', str(keepalive_requests))
            .replace('@STATIC_LOCATION@', static_location))
        config = config.replace('127.0.0.6:22002', f'{front}:22002')
        backend = 'unix:/bench/origin.sock' if unix_backend else '127.0.0.1:22019'
        if workload == H2_ORIGIN:
            config = config.replace('proxy_http_version 1.1;', 'proxy_http_version 2;').replace('127.0.0.1:22019', backend)
        elif workload == XRAY_GRPC:
            config = config[:config.index('        location / {')] + '''        location / {
            grpc_pass grpc://127.0.0.1:22019;
            grpc_set_header X-Forwarded-For $remote_addr;
        }
    }
}
'''.replace('grpc://127.0.0.1:22019', backend if unix_backend else 'grpc://' + backend)
        path = stage/'nginx.conf'
        path.write_text(config)
        path.chmod(0o444)
    elif workload not in ('r1811', NATIVE_H2) and not native_relay:
        protocols = 'h1 h2' if h2 else 'h1'
        handler = 'file_server {\n        root /bench\n    }' if static else 'reverse_proxy 127.0.0.1:22019'
        if workload in (H2_ORIGIN, XRAY_GRPC):
            handler = 'reverse_proxy h2c://127.0.0.1:22019'
        path = stage/'Caddyfile'
        path.write_text(f'''{{
    admin off
    auto_https off
    servers {{
        protocols {protocols}
    }}
}}
https://127.0.0.6:22002 {{
    bind 127.0.0.6
    tls /bench/cert.pem /bench/key.pem {{
        protocols tls1.3
    }}
    {handler}
}}
''')
        path.chmod(0o444)


def xray_configs(stage, front, channels=1, unix_backend=False):
    peer = str(uuid.uuid4())
    grpc = dict(network='grpc', grpcSettings=dict(serviceName='caddy-se-benchmark'))
    log = dict(access='none', loglevel='error')
    allowed = dict(action='allow', network='tcp', ip=['127.0.0.1/32'], port='22021')
    address = f'{stage / "origin.sock"},0666' if unix_backend else '127.0.0.1'
    server = dict(log=log, inbounds=[dict(listen=address, port=22019,
        protocol='vless', settings=dict(clients=[dict(id=peer)], decryption='none'), streamSettings=grpc)],
        outbounds=[dict(protocol='freedom', settings=dict(finalRules=[allowed, dict(action='block')]))])
    transport = dict(grpc, security='tls', tlsSettings=dict(serverName=front, alpn=['h2']))
    client = dict(log=log, inbounds=[dict(tag='load', listen='127.0.0.1', port=22020,
        protocol='dokodemo-door', settings=dict(address='127.0.0.1', port=22021, network='tcp'))],
        outbounds=[dict(tag=f'grpc-path-{index}', protocol='vless', settings=dict(vnext=[dict(address=front, port=22002,
            users=[dict(id=peer, encryption='none')])]), streamSettings=transport) for index in range(channels)])
    if channels>1:
        client['routing'] = dict(rules=[dict(type='field', inboundTag=['load'], balancerTag='grpc-paths')],
            balancers=[dict(tag='grpc-paths', selector=['grpc-path-'], strategy=dict(type='roundRobin'))])
    paths = (stage/'xray-server.json', stage/'xray-client.json')
    for path, config in zip(paths, (server, client)):
        path.write_text(json.dumps(config), encoding='utf-8')
        path.chmod(0o600)
    return paths


def established_to(port):
    return len(output('ss', '-Hnt', 'state', 'established', f'( dport = :{port} )').splitlines())


def listening_on(port):
    return bool(output('ss', '-Hltn', f'( sport = :{port} )'))


def measure(cgroup, stage, dist, variant, workload, rate, size, seconds, origin_cpus, client_cpus, auxiliary, front,
            streams, channels, unix_backend, save_timings, xray_server_gogc, xray_server_memory_limit_mib):
    wait_for(lambda: socket_ready(22002, front))
    token = secrets.token_hex(24)
    collected = {}
    before = {}
    env = dict(os.environ, GOMAXPROCS='2', HTTP_WINDOW_TOKEN=token)
    static = workload.startswith('static-')
    h2 = workload.endswith('-h2') or workload == H2_ORIGIN
    grpc = workload == XRAY_GRPC
    unix_origin = (variant == 'caddy-se' and workload == 'r1811') or (unix_backend and workload == H2_ORIGIN)
    origin = stage / 'origin.sock'
    origin_port = 22021 if grpc else 22019
    address = 'unix/' + str(origin) if unix_origin else f'127.0.0.1:{origin_port}'
    with ExitStack() as stack:
        peak_fd = os.open(cgroup / 'memory.peak', os.O_RDWR | os.O_CLOEXEC)
        stack.callback(os.close, peak_fd)
        if not static:
            origin_command = [str(dist / 'origin-transport'), '-mode', 'origin']
            if workload == H2_ORIGIN:
                origin_command = [auxiliary]
            address_flags = ['-unix-socket', str(origin)] if unix_backend and workload == H2_ORIGIN else ['-addr', address]
            source = subprocess.Popen(['taskset', '-c', origin_cpus, *origin_command,
                *address_flags, '-response-bytes', str(size)], env=env, stdout=sys.stderr)
            stack.callback(stop, source)
            wait_for(origin.is_socket if unix_origin else lambda: socket_ready(origin_port), source)
        if unix_origin:
            origin.chmod(0o666 if unix_backend else 0o777)
        if grpc:
            server_config, client_config = xray_configs(stage, front, channels, unix_backend)
            server_env = dict(env)
            if xray_server_gogc is not None:
                server_env['GOGC'] = str(xray_server_gogc)
            if xray_server_memory_limit_mib is not None:
                server_env['GOMEMLIMIT'] = f'{xray_server_memory_limit_mib}MiB'
            xray_server = subprocess.Popen(['sh', '-ec', 'printf "%s\\n" "$$" > "$1/cgroup.procs"; shift; exec "$@"',
                'bench-xray', str(cgroup), auxiliary, 'run', '-c', str(server_config)], env=server_env, stdout=sys.stderr)
            stack.callback(stop, xray_server)
            wait_for(origin.is_socket if unix_backend else lambda: listening_on(22019), xray_server)
            xray_client = subprocess.Popen(['taskset', '-c', client_cpus, auxiliary, 'run', '-c', str(client_config)],
                env=dict(env, SSL_CERT_FILE=str(stage/'cert.pem')), stdout=sys.stderr)
            stack.callback(stop, xray_client)
            wait_for(lambda: listening_on(22020), xray_client)

        class ResourceWindow(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.headers.get('Authorization') != 'Bearer ' + token:
                    self.send_error(403)
                    return
                phase = self.path.removeprefix('/')
                if phase == 'begin' and not before:
                    if unix_backend:
                        established = output('ss', '-Hxn', 'state', 'established')
                        collected['unix_to_backend'] = sum(str(origin) in row.split() for row in established.splitlines())
                        if not collected['unix_to_backend'] or established_to(22019):
                            self.send_error(409, 'Private Unix backend path is missing')
                            return
                    if grpc:
                        counts = dict(tcp_to_proxy=established_to(22002), tcp_to_xray=established_to(22019),
                            tcp_to_echo_origin=established_to(22021))
                        ids = (cgroup/'cgroup.procs').read_text().split()
                        if (counts['tcp_to_proxy'] != channels or counts['tcp_to_echo_origin'] != streams or
                            (not unix_backend and not counts['tcp_to_xray']) or str(xray_server.pid) not in ids):
                            self.send_error(409, 'gRPC path or Xray resource group is missing')
                            return
                        collected.update(counts)
                    os.write(peak_fd, b'0')
                    before.update(cpu_stats(cgroup))
                    before['pgfault'] = page_faults(cgroup)
                elif phase == 'end' and before and 'cpu_seconds' not in collected:
                    after = cpu_stats(cgroup)
                    os.lseek(peak_fd, 0, os.SEEK_SET)
                    collected.update(cpu_seconds=(after['usage_usec'] - before['usage_usec'])/1e6,
                        cpu_system_seconds=(after['system_usec'] - before['system_usec'])/1e6,
                        page_faults=page_faults(cgroup)-before['pgfault'],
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
                path = '/payload.bin' if static else '/'
                protocol_flags = (['-h2-connections', str(H2_CONNECTIONS), '-h2-ca-file', str(stage/'cert.pem')]
                    if h2 else ['-fixed-connections'] + ([] if grpc else ['-fixed-ca-file', str(stage/'cert.pem')]))
                timing_flags = ['-timings-json', str(stage/'timings.json')] if save_timings else []
                url = 'http://127.0.0.1:22020/' if grpc else f'https://{front}:22002{path}'
                client = subprocess.run(['taskset', '-c', client_cpus, str(dist/'https-load'),
                    '-url', url, '-response-bytes', str(size), '-requests', count,
                    '-rate', str(rate), '-concurrency', str(streams), '-warmup', str(streams), '-reuse-body-buffer',
                    '-kernel-pacing', *protocol_flags, *timing_flags,
                    '-window-control', f'http://127.0.0.1:{server.server_port}'], env=env,
                    text=True, stdout=subprocess.PIPE, check=True, timeout=seconds + 45)
                report = json.loads(client.stdout)
                if 'cpu_seconds' not in collected or report['requests'] != int(count) or report['response_bytes'] != size:
                    raise RuntimeError('Incomplete measurement')
                errors = ('errors', 'fetch_errors', 'body_errors', 'payload_errors', 'status_errors')
                if h2:
                    errors += ('protocol_errors',)
                    connections_ok = report['tcp_connections_opened'] == report['h2_connections'] == H2_CONNECTIONS
                else:
                    connections_ok = report['fixed_tcp_connections'] == streams
                if any(report[k] for k in errors) or not connections_ok:
                    raise RuntimeError(f'Request integrity failed: {report}')
                print(json.dumps({**report, **collected,
                    'delivered_mib_s': size * report['requests_per_second'] / 2**20}))
            finally:
                server.shutdown()
                thread.join()


def window(args, stage, label, rate, proxy, origin, client, coordinator):
    nginx = label == 'nginx'
    size = args.response_bytes or PROFILES[rate]
    write_proxy_config(stage, args.workload, nginx, proxy, size, rate * args.seconds, args.front,
                       args.native_relay, args.unix_backend)
    if nginx:
        launch = ['--entrypoint', '/usr/sbin/nginx', args.nginx_image, '-c', '/bench/nginx.conf']
    elif args.workload == 'r1811':
        launch = [args.se_image]
    elif args.workload == NATIVE_H2 or args.native_relay:
        backend = 'unix:/bench/origin.sock' if args.unix_backend else '22019'
        launch = [args.se_image, '22002', backend, '/bench/cert.pem', '/bench/key.pem']
    else:
        launch = ['--env', 'GOMAXPROCS=2', '--env', 'XDG_CONFIG_HOME=/tmp/config',
            '--env', 'XDG_DATA_HOME=/tmp/data', args.se_image, 'run', '--config', '/bench/Caddyfile']
    name = 'caddy-se-bench-' + secrets.token_hex(6)
    cid = output('docker', 'run', '-d', '--name', name, '--label', 'org.caddy-se.benchmark=true',
        '--network', 'none', '--cpuset-cpus', ','.join(map(str,proxy)), '--cpus', '2', '--cpu-shares', '2',
        '--memory', '256m', '--memory-swap', '256m', '--read-only', '--tmpfs', '/tmp:rw,size=32m,mode=1777',
        '--pids-limit', '64', '--user', '10001:10001', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
        '--mount', f'type=bind,src={stage},dst=/bench,readonly', *launch)
    try:
        pid_text, image_id = output('docker','inspect','--format','{{.State.Pid}} {{.Image}}',cid).split()
        pid = int(pid_text)
        if not pid:
            raise RuntimeError('Proxy exited at startup')
        line, = [row for row in Path(f'/proc/{pid}/cgroup').read_text().splitlines() if row.startswith('0::/')]
        cgroup = Path('/sys/fs/cgroup') / line[4:]
        if (cgroup/'memory.max').read_text().strip() != '268435456' or (cgroup/'cpu.max').read_text().split() != ['200000','100000']:
            raise RuntimeError('Docker did not apply the requested cgroup limits')
        if not (cgroup/'memory.peak').is_file():
            raise RuntimeError('A cgroup v2 kernel with resettable memory.peak is required')
        result = json.loads(output('nsenter','--target',pid,'--net','--','taskset','-c',coordinator,
            sys.executable, Path(__file__).resolve(), '--measure', cgroup, stage, args.artifacts,
            label, args.workload, rate, size, args.seconds, origin, client, args.auxiliary or '', args.front,
            args.streams, args.grpc_channels, int(args.unix_backend), int(args.timings_dir is not None),
            '' if args.xray_server_gogc is None else args.xray_server_gogc,
            '' if args.xray_server_memory_limit_mib is None else args.xray_server_memory_limit_mib))
        return dict(image_id=image_id, **result)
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
    parser.add_argument('--timings-dir', type=Path, help='save compressed per-request timings after each resource window')
    parser.add_argument('--rates', type=int, nargs='+', choices=tuple(PROFILES))
    parser.add_argument('--response-bytes', type=int, help='override the profile response sizes')
    parser.add_argument('--streams', type=int, help='maximum concurrent benchmark exchanges')
    parser.add_argument('--seconds', type=int, default=20)
    parser.add_argument('--cpus', type=int, nargs=8, help='eight allowed logical CPUs, in role order')
    parser.add_argument('--start-with', choices=('nginx', 'caddy-se'), default='nginx',
                        help='first proxy in the first pair at each rate (default: nginx)')
    parser.add_argument('--nginx-image', default=NGINX)
    parser.add_argument('--se-image', help='use a prebuilt image (required outside r1811)')
    parser.add_argument('--workload', choices=WORKLOADS, default='r1811')
    parser.add_argument('--h2-origin', type=Path, help='compiled HTTP/2 loopback origin')
    parser.add_argument('--xray', type=Path, help='stock Linux Xray executable')
    parser.add_argument('--xray-server-gogc', type=int, metavar='PERCENT',
                        help='set GOGC for the Xray server in both grpc-xray variants')
    parser.add_argument('--xray-server-memory-limit-mib', type=int, metavar='MIB',
                        help='set the Xray server Go memory limit in both grpc-xray variants')
    parser.add_argument('--grpc-channels', type=int, default=1, help='physical Xray TLS connections')
    parser.add_argument('--native-relay', action='store_true', help='run the native TLS relay for an end-to-end workload')
    parser.add_argument('--unix-backend', action='store_true', help='connect both proxies to the same type of local Unix socket')
    parser.add_argument('--smoke', action='store_true', help='four short windows with overlapping CPU roles')
    args = parser.parse_args()
    if args.native_relay and args.workload not in (H2_ORIGIN, XRAY_GRPC):
        parser.error('--native-relay requires an end-to-end workload')
    if args.unix_backend and not args.native_relay:
        parser.error('--unix-backend requires --native-relay')
    if args.xray_server_gogc is not None:
        if args.workload != XRAY_GRPC:
            parser.error('--xray-server-gogc requires grpc-xray')
        if args.xray_server_gogc < 0:
            parser.error('--xray-server-gogc must be a non-negative percentage')
    if args.xray_server_memory_limit_mib is not None:
        if args.workload != XRAY_GRPC:
            parser.error('--xray-server-memory-limit-mib requires grpc-xray')
        if args.xray_server_memory_limit_mib < 1:
            parser.error('--xray-server-memory-limit-mib must be positive')
        if args.xray_server_memory_limit_mib > (2**63 - 1) // 2**20:
            parser.error('--xray-server-memory-limit-mib exceeds Go\'s GOMEMLIMIT range')
    args.front = '127.0.0.1' if args.workload == NATIVE_H2 or args.native_relay else '127.0.0.6'
    if args.streams is None:
        args.streams = 16 if args.workload == XRAY_GRPC else 64
    args.rates = args.rates or ((100, 200) if args.workload == XRAY_GRPC else DEFAULT_RATES)
    if sys.platform != 'linux' or platform.machine() != 'x86_64' or os.geteuid() != 0:
        parser.error('run with sudo on x86_64 Linux')
    if not 1 <= args.seconds <= 600 or len(args.rates) != len(set(args.rates)):
        parser.error('use unique rates and windows from 1 to 600 seconds')
    if args.workload != 'r1811' and not args.se_image:
        parser.error('provide the candidate image with --se-image')
    if args.response_bytes is not None and not 1 <= args.response_bytes <= 8*2**20:
        parser.error('response size must be between one byte and 8 MiB')
    if not H2_CONNECTIONS <= args.streams <= 128:
        parser.error('stream count must be between eight and 128')
    if not 1 <= args.grpc_channels <= args.streams or args.streams % args.grpc_channels:
        parser.error('the channel count must divide the stream count')
    if args.grpc_channels != 1 and args.workload != XRAY_GRPC:
        parser.error('--grpc-channels requires grpc-xray')
    args.auxiliary = {H2_ORIGIN: args.h2_origin, XRAY_GRPC: args.xray}.get(args.workload)
    if args.workload in (H2_ORIGIN, XRAY_GRPC):
        if args.auxiliary is None or not args.auxiliary.is_file() or not os.access(args.auxiliary, os.X_OK):
            parser.error('provide an executable with --h2-origin or --xray for this workload')
        args.auxiliary = args.auxiliary.resolve()
    if args.workload == XRAY_GRPC and args.response_bytes is None:
        args.response_bytes = 524288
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
    scope = 'proxy and stock Xray server' if args.workload == XRAY_GRPC else 'proxy only'
    second_proxy = 'caddy-se' if args.start_with == 'nginx' else 'nginx'
    proxy_order = [args.start_with, second_proxy, second_proxy, args.start_with]
    data = dict(schema=1, scope=scope, workload=args.workload, native_relay=args.native_relay, smoke=args.smoke,
        kernel=platform.release(), proxy_cpus=proxy, origin_cpus=origin, client_cpus=client,
        coordinator_cpu=coordinator, nginx_image=args.nginx_image, se_image=args.se_image,
        proxy_order=proxy_order, windows=[])
    if args.workload in (H2_ORIGIN, XRAY_GRPC):
        data['backend_transport'] = 'unix' if args.unix_backend else 'tcp'
    if args.auxiliary:
        with args.auxiliary.open('rb') as stream:
            data['auxiliary_sha256'] = file_digest(stream,'sha256').hexdigest()
        if args.workload == XRAY_GRPC:
            data['xray_version'] = output(args.auxiliary, 'version').splitlines()[0]
            data['grpc_channels'] = args.grpc_channels
            data['streams'] = args.streams
            if args.xray_server_gogc is not None:
                data['xray_server_gogc'] = args.xray_server_gogc
            if args.xray_server_memory_limit_mib is not None:
                data['xray_server_memory_limit_mib'] = args.xray_server_memory_limit_mib
    if args.output.exists():
        parser.error('choose a new --output path to keep the previous results')
    if args.timings_dir is not None:
        args.timings_dir.mkdir(parents=True, exist_ok=True)
    images = {}
    with tempfile.TemporaryDirectory(prefix='caddy-se-run-') as path:
        for rate in args.rates:
            for position, label in enumerate(proxy_order, 1):
                stage = Path(path)/f'{rate}-{position}'
                stage.mkdir(mode=0o755)
                stage.chmod(0o755)
                command('openssl','req','-x509','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256','-nodes',
                    '-days','1','-subj',f'/CN={args.front}','-addext',f'subjectAltName=IP:{args.front}',
                    '-keyout',stage/'key.pem','-out',stage/'cert.pem',stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                (stage/'key.pem').chmod(0o444)
                (stage/'cert.pem').chmod(0o444)
                row = window(args, stage, label, rate, proxy, origin, client, coordinator)
                if images.setdefault(label, row['image_id']) != row['image_id']:
                    raise RuntimeError(f'{label} image changed during the comparison')
                if args.timings_dir is not None:
                    timings = args.timings_dir/f'{args.output.stem}-{rate}-{position}-timings.json.gz'
                    with (stage/'timings.json').open('rb') as raw, gzip.open(timings, 'xb') as archive:
                        shutil.copyfileobj(raw, archive)
                    row['timings_file'] = os.path.relpath(timings.resolve(), args.output.resolve().parent)
                data['windows'].append(dict(rate=rate, position=position, proxy=label, **row))
                publish(args.output, data)
                print(f'{rate:>5} {label:>8}  {row["delivered_mib_s"]:.3f} MiB/s  CPU {row["cpu_seconds"]:.3f} s  '
                      f'peak {row["peak_memory_mib"]:.2f} MiB  p99 {row["scheduled_p99_ms"]:.3f} ms', flush=True)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--measure']:
        (cgroup, stage, dist, variant, workload, rate, size, seconds, origin, client, auxiliary, front,
         streams, channels, unix_backend, save_timings, xray_server_gogc, xray_server_memory_limit_mib) = sys.argv[2:]
        measure(Path(cgroup), Path(stage), Path(dist), variant, workload, int(rate), int(size), int(seconds), origin, client,
            auxiliary, front, int(streams), int(channels), unix_backend == '1', save_timings == '1',
            None if xray_server_gogc == '' else int(xray_server_gogc),
            None if xray_server_memory_limit_mib == '' else int(xray_server_memory_limit_mib))
    else:
        signal.signal(signal.SIGTERM, lambda _sig, _frame: sys.exit(143))
        main()
