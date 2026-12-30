"""Materialize synthetic configurations for the 256-tunnel profile in a new lab directory."""
import argparse
import json
import os
import re
import subprocess as sp
import uuid
from pathlib import Path

here = Path(__file__).resolve().parent

def prepare(base, xray, mode, tcp):
    def cmd(*args):
        return sp.check_output([xray, *args[1:]], text=True, timeout=8)

    def write(name, data):
        if name == 'S.json' and tcp:
            routes = data['apps']['layer4']['servers']['front']['routes']
            for row, port in zip(routes[1:3], (7678, 7674)):
                row['handle'][0]['upstreams'][0]['dial'] = ['127.0.0.1:' + str(port)]
        with (base / name).open('x') as out:
            json.dump(data, out, indent=2)

    # The archived template only writes configurations. Generate fresh test identities.
    env = dict(base=base, mode=mode, transport=(), cmd=cmd, write=write, uuid=uuid,
               os=os, re=re)
    p = here / 'configs-16.py.txt'
    exec(compile(p.read_text(), str(p), 'exec'), env)
    env['configs']()
    sp.run(['openssl', 'req', '-new', '-x509', '-newkey', 'ec', '-pkeyopt',
            'ec_paramgen_curve:prime256v1', '-nodes', '-days', '1',
            '-subj', '/CN=localhost', '-addext',
            'subjectAltName=DNS:localhost,DNS:vision.test,DNS:trojan.test,DNS:site.test',
            '-keyout', str(base / 'eckey.pem'), '-out', str(base / 'ec.pem')],
           check=True, timeout=10)
    for name in ('client', 'serverT', 'server'):
        sp.run([xray, 'run', '-test', '-config', str(base / (name + '.json'))],
               check=True, timeout=10, stdout=sp.DEVNULL)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('xray', type=Path)
    parser.add_argument('--tcp', action='store_true', help='use serverT.json on the SE lane too')
    parser.add_argument('--mode', choices=['stream-one', 'packet-up'], default='stream-one')
    args = parser.parse_args()
    base = args.directory.absolute()
    if not __debug__ or base.exists() or base.is_symlink():
        raise SystemExit('Use a new private directory with Python assertions enabled.')
    os.umask(0o077)
    base.mkdir(mode=0o700)
    prepare(base, args.xray.resolve(strict=True), args.mode, args.tcp)
    print('Prepared independent client, proxy and server configurations in', base)
