#!/usr/bin/env python3
"""Run the released HTTP/2 and stock Xray comparisons on Linux amd64."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
from urllib.request import Request, urlopen
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PROVENANCE = ROOT / 'results/h2-release-provenance.json'
IMAGE = 'caddy-se-bench:h2-32k'
BASE_ASSETS = ('caddy-se-worker', 'https-load', 'origin-transport')


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def check(path, expected):
    if digest(path) != expected:
        raise ValueError(f'SHA-256 mismatch: {path}')
    return path


def download(cache, url, expected, supplied):
    if supplied:
        return check(supplied.resolve(), expected)
    target = cache / url.rsplit('/', 1)[-1]
    if not target.exists():
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as stream:
            name = Path(stream.name)
            try:
                request = Request(url, headers={'User-Agent': 'Caddy-SE-h2-benchmark'})
                with urlopen(request, timeout=120) as response:
                    shutil.copyfileobj(response, stream)
                stream.close()
                check(name, expected).replace(target)
            finally:
                name.unlink(missing_ok=True)
    return check(target, expected)


def run(*args, **kwargs):
    return subprocess.run([str(arg) for arg in args], check=True, **kwargs)


def image_id(tag):
    inspected = subprocess.run(['docker', 'image', 'inspect', '--format', '{{.Id}}', tag],
                               text=True, capture_output=True)
    return inspected.stdout.strip() if inspected.returncode == 0 else None


def build_image(assets, base, cache, supplied):
    present = image_id(base['tag'])
    if present is None:
        path = download(cache, base['url'], base['sha256'], supplied)
        run('docker', 'load', '-i', path)
        present = image_id(base['tag'])
    if present not in (base['config_id'], base['manifest_id']):
        raise ValueError(f'Unexpected image ID for {base["tag"]}: {present}')
    with tempfile.TemporaryDirectory(prefix='caddy-se-h2-image-') as temp:
        context = Path(temp)
        for binary in ('caddy', 'caddy-worker'):
            shutil.copy2(assets / binary, context / binary)
        shutil.copy2(HERE / 'Dockerfile.h2', context / 'Dockerfile')
        run('docker', 'build', '--platform', 'linux/amd64', '--network=none', '-t', IMAGE, context)


def prepare_xray(out, cache, xray, supplied):
    archive = download(cache, xray['url'], xray['archive_sha256'], supplied)
    target = out / 'xray'
    with ZipFile(archive) as zipped, zipped.open('xray') as source, target.open('xb') as stream:
        shutil.copyfileobj(source, stream)
    check(target, xray['binary_sha256']).chmod(0o755)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--assets', type=Path, required=True, help='extracted h2-32k release bundle')
    parser.add_argument('--output', type=Path, required=True, help='new results directory')
    parser.add_argument('--cache', type=Path, default=Path('.build/h2-cache'))
    parser.add_argument('--cpus', type=int, nargs=8, help='proxy pair, origin pair, client pair, coordinator, spare')
    parser.add_argument('--suite', choices=('all', 'http2', 'grpc'), default='all')
    parser.add_argument('--smoke', action='store_true', help='two-second checks on both protocol paths')
    parser.add_argument('--base-archive', type=Path, help='local copy of the pinned R1811 Docker image')
    parser.add_argument('--xray-archive', type=Path, help='local copy of the pinned official Xray ZIP')
    args = parser.parse_args()
    if sys.platform != 'linux' or platform.machine() != 'x86_64' or os.geteuid() != 0:
        parser.error('run with sudo on Linux amd64')
    missing = [name for name in ('docker', 'openssl', 'nsenter', 'taskset', 'ss') if not shutil.which(name)]
    if missing:
        parser.error('missing commands: ' + ', '.join(missing))
    provenance = json.loads(PROVENANCE.read_bytes())
    assets = args.assets.resolve()
    out, cache = args.output.resolve(), args.cache.resolve()
    for name, pin in provenance['assets'].items():
        path = check(assets / name, pin['sha256'])
        if not os.access(path, os.X_OK):
            parser.error(f'asset is not executable: {path}')
    cpus = args.cpus or sorted(os.sched_getaffinity(0))[:8]
    if len(set(cpus)) != 8 or not set(cpus) <= os.sched_getaffinity(0):
        parser.error('select eight distinct CPUs available to the process')
    out.mkdir(parents=True, exist_ok=False)
    cache.mkdir(parents=True, exist_ok=True)
    manifest = out / 'benchmark-assets.json'
    manifest.write_text(json.dumps({'assets': {k: provenance['assets'][k] for k in BASE_ASSETS}}, indent=2)+'\n')
    build_image(assets, provenance['base'], cache, args.base_archive)
    if image_id(provenance['nginx_image']) is None:
        run('docker', 'pull', '--platform', 'linux/amd64', provenance['nginx_image'])
    common = [
        sys.executable, HERE / 'run.py', '--artifacts', assets, '--asset-manifest', manifest,
        '--timings-dir', out / 'timings', '--se-image', IMAGE, '--nginx-image', provenance['nginx_image'],
        '--native-relay', '--unix-backend', '--response-bytes', 524288, '--cpus', *cpus,
        '--seconds', 2 if args.smoke else 45,
    ]
    if args.suite in ('all', 'http2'):
        http = common + ['--workload', 'proxy-h2-h2c', '--h2-origin', assets / 'h2-origin']
        run(*http, '--rates', *([400] if args.smoke else [400, 500]), '--output', out / 'http2.json')
        if not args.smoke:
            run(*http, '--rates', 500, 400, '--start-with', 'caddy-se', '--output', out / 'http2-repeat.json')
    if args.suite in ('all', 'grpc'):
        xray = prepare_xray(out, cache, provenance['xray'], args.xray_archive)
        run(*common, '--workload', 'grpc-xray', '--xray', xray, '--grpc-channels', 4,
            '--xray-server-memory-limit-mib', 16, '--rates', *([100] if args.smoke else [100, 200]),
            '--output', out / 'grpc.json')


if __name__ == '__main__':
    main()
