#!/usr/bin/env python3
"""Build the native HTTP/2 relay, launcher and h2c fixture on Linux amd64."""

import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import platform
import tempfile

from build import ROOT, run, unpack


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cache', type=Path, default=Path('.build/source-cache'))
    parser.add_argument('--jobs', type=int, default=2)
    args = parser.parse_args()
    if platform.system() != 'Linux' or platform.machine() != 'x86_64' or args.jobs < 1:
        parser.error('use Linux amd64 and a positive job count')
    out, cache = args.output.resolve(), args.cache.resolve()
    out.mkdir(parents=True, exist_ok=False)
    cache.mkdir(parents=True, exist_ok=True)
    src = ROOT / 'experimental/native-http2'
    with tempfile.TemporaryDirectory(prefix='caddy-se-h2-source-') as temporary:
        work = Path(temporary)
        aws = unpack('aws-lc', cache, work)
        run('patch', '-p1', '-i', src/'aws-lc-h2-release.patch', cwd=aws)
        build = work / 'aws-build'
        run('cmake', '-S', aws, '-B', build, '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release',
            '-DBUILD_SHARED_LIBS=OFF', '-DBUILD_TESTING=OFF')
        run('cmake', '--build', build, '--target', 'ssl', 'crypto', '--parallel', args.jobs)
        run('cc', '-O3', '-std=c11', '-Wall', '-Wextra', '-Werror', '-I', aws/'include',
            '-c', src/'relay-h2c.c', '-o', work/'relay.o')
        run('c++', work/'relay.o', build/'ssl/libssl.a', build/'crypto/libcrypto.a',
            '-pthread', '-ldl', '-lm', '-o', out/'caddy-worker')
        run('cc', '-O2', '-std=c11', '-Wall', '-Wextra', '-Werror',
            ROOT/'benchmark/native-h2-balanced-launcher.c', '-o', out/'caddy')
        run('go', 'build', '-trimpath', '-o', out/'h2-origin', ROOT/'benchmark/h2-origin/main.go',
            env=dict(os.environ, CGO_ENABLED='0', GOAMD64='v1'))
    hashes = {}
    for path in sorted(out.iterdir()):
        with path.open('rb') as stream:
            hashes[path.name] = file_digest(stream, 'sha256').hexdigest()
    (out/'build-provenance.json').write_text(json.dumps(hashes, indent=2)+'\n')


if __name__ == '__main__':
    main()
