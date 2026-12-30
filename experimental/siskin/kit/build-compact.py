"""Reproduce the Rust-linked baseline, static SNI routes, TLS policy and small-span build."""
from pathlib import Path
import hashlib
import os
import subprocess as sp
import sys

kit=Path(__file__).resolve().parent
repo,out,lib=map(lambda p:Path(p).resolve(),sys.argv[1:4])
if sys.flags.optimize:
    raise SystemExit('run without -O')
if out.exists() or out.is_relative_to(repo):
    raise SystemExit('choose a new path outside the source tree')
def run(*a):
    sp.run(a,check=True)
def digest(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()
for row in (kit/'SHA256SUMS').read_text(encoding='ascii').splitlines():
    expected,name=row.split('  ')
    if Path(name).name!=name or digest(kit/name)!=expected:
        raise SystemExit('invalid input '+name)
if digest(lib)!= (lib.parent/(lib.name+'.sha256')).read_text().split()[0]:
    raise SystemExit('unverified local archive')
go=sp.check_output(['go','env','GOROOT','GOMODCACHE'],encoding='utf-8').splitlines()
if Path(go[0]).resolve().is_relative_to(Path(go[1]).resolve()):
    raise SystemExit('Go must be installed outside the module cache for runtime overlays')
out.mkdir()
py=sys.executable
run(py,kit/'build.py',repo,out/'reference',lib)
run(py,kit/'compact-static.py',repo,out/'reference',out/'single')
run(py,kit/'compact-tls.py',repo,out/'single',out/'local')
run(py,kit/'compact-span.py',out/'local',out/'span')
os.environ.update(CGO_ENABLED='1', GOAMD64='v1', CGO_CFLAGS='-DSE_XHTTP_LIB_'+digest(lib))
os.chdir(repo/'cmd/bedolaga-caddy')
tags='nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp,se_ready,se_nonblocking'
flags=['-trimpath','-tags',tags,'-modfile=./.se-assets-b0112d1f/gate.mod']
testflags=[*flags,'-overlay='+str(out/'span/test.json')]
pkgs=['github.com/mholt/caddy-l4/layer4','github.com/mholt/caddy-l4/modules/l4proxy','github.com/mholt/caddy-l4/modules/l4tls']
run('go','vet',*testflags,*pkgs)
if sys.platform.startswith("linux") and sp.check_output(['go','env','GOHOSTARCH']).strip()==b'amd64':
    run('go','test',*testflags,'-count=3','-run','^Test(SE|Ready|PrefetchedStream|Connection_|ProxyFastPath|MatchTLS|SingleClientHello)',*pkgs,'.')
    run('go','test','-race',*testflags,'-count=3','-run','^Test(SE|Ready|PrefetchedStream|Connection_|ProxyFastPath|MatchTLS|SingleClientHello)',*pkgs)
    run('go','test',*testflags,'-count=3',kit/'compact-span_test.go')
binary=out/'span/caddy-se'
run('go','build',*flags,'-overlay='+str(out/'span/overlay.json'),'-ldflags','-s -w','-o',binary,'.')
print('SHA256',digest(binary),binary)

