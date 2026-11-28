#!/usr/bin/env python3
"""Build the Linux HTTP worker and fixture with pinned source dependencies."""
import argparse
from hashlib import file_digest
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import tempfile
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
DEPS = {
    'aws-lc': ('https://api.github.com/repos/aws/aws-lc/tarball/v5.15.0',
               '31b05a63518b1e16f00703875d31fbf789a17a6b1b15ec45eabc82bc7d0540f3'),
    'llhttp': ('https://github.com/nodejs/llhttp/archive/refs/tags/release/v9.4.3.tar.gz',
               '1eb813c7437b31a87496a1cd3ed79f00746720f5e7e29c79b42c02cb69f36c39'),
    'zlib': ('https://zlib.net/zlib-1.4.tar.gz',
             '02dd159783677a749c04adbdd02b55b8a2bcc7e054f51b76b549199a916ad584'),
}


def run(*args, **kwargs):
    subprocess.run([str(a) for a in args], check=True, **kwargs)


def digest(file):
    with file.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def unpack(name, cache, work):
    url, pin = DEPS[name]
    archive = cache / f'{name}-{pin[:12]}.tar.gz'
    if not archive.exists():
        temp = archive.with_suffix('.tmp')
        try:
            with urlopen(Request(url,headers={'User-Agent':'Caddy-SE-source-build'}),timeout=120) as data, temp.open('wb') as stream:
                shutil.copyfileobj(data,stream)
            if digest(temp) != pin:
                raise ValueError(f'Source checksum mismatch: {name}')
            temp.replace(archive)
        finally:
            temp.unlink(missing_ok=True)
    if digest(archive) != pin:
        raise ValueError(f'Cached source checksum mismatch: {name}')
    target = work / name
    target.mkdir()
    with tarfile.open(archive,'r:gz') as tar:
        tar.extractall(target, filter='data')
    source, = target.iterdir()
    return source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--cache',type=Path,default=Path('.build/source-cache'))
    parser.add_argument('--jobs',type=int,default=2)
    args = parser.parse_args()
    if platform.system() != 'Linux' or platform.machine() != 'x86_64' or args.jobs < 1:
        parser.error('use Linux x86_64 and a positive job count')
    out, cache = args.output.resolve(), args.cache.resolve()
    out.mkdir(parents=True,exist_ok=False)
    cache.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='caddy-se-source-') as directory:
        work = Path(directory)
        aws, llhttp, zlib = (unpack(name,cache,work) for name in DEPS)
        patched=work/'aws-build'; upstream=work/'aws-client-build'
        # The historical load client uses unmodified AWS-LC. Build it before applying the worker patches.
        for build in (upstream, patched):
            if build == patched:
                for patch in sorted((ROOT/'patches').glob('*.patch')):
                    run('patch','-p1','-i',patch,cwd=aws)
            run('cmake','-S',aws,'-B',build,'-G','Ninja','-DCMAKE_BUILD_TYPE=Release',
                '-DBUILD_TESTING=OFF','-DBUILD_SHARED_LIBS=OFF')
            run('cmake','--build',build,'--target','ssl','crypto','--parallel',args.jobs)
        native=ROOT/'experimental/native-http'
        units=[native/name for name in ('native-http-server.c','native-http.c','native-gzip.c')]
        units+=sorted((llhttp/'src').glob('*.c'))
        units += [zlib/f'{name}.c' for name in ('adler32','crc32','deflate','inffast','inflate','inftrees','trees','zutil')]
        objects=[]
        for index,source in enumerate(units):
            obj=work/f'{index}.o'
            run('cc','-O3','-std=gnu11','-DNATIVE_HTTP_TLS','-DNATIVE_HTTP_TLS_BUFFER_SIZE=65536','-DNATIVE_HTTP_TLS_READ_AHEAD',
                '-I',native,'-I',aws/'include','-I',llhttp/'include','-I',zlib,'-c',source,'-o',obj)
            objects.append(obj)
        run('c++',*objects,patched/'ssl/libssl.a',patched/'crypto/libcrypto.a','-lpthread','-ldl','-lm','-o',out/'caddy-se-worker')
        env=dict(os.environ,GOAMD64='v1',CGO_ENABLED='1',CGO_CFLAGS=f'-O2 -I{aws / "include"}',
                 CGO_LDFLAGS=f'{upstream / "ssl/libssl.a"} {upstream / "crypto/libcrypto.a"} -lstdc++ -lpthread -ldl -lm')
        run('go','build','-trimpath','-o',out/'https-load',*sorted((ROOT/'benchmark/client').glob('*.go')),env=env)
        run('go','build','-trimpath','-o',out/'origin-transport',*sorted((ROOT/'benchmark/origin').glob('*.go')),
            env=dict(os.environ,CGO_ENABLED='0',GOAMD64='v1'))
    files={name:{'sha256':digest(out/name)} for name in ('caddy-se-worker','https-load','origin-transport')}
    (out/'build-provenance.json').write_text(json.dumps({'assets':files,'source_build':True},indent=2)+'\n')


if __name__=='__main__':
    main()
