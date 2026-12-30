"""Build the single-process SE trial with an audited Caddy, Go and Rust overlay."""
from pathlib import Path
import hashlib, os, sys, subprocess as sp
kit=Path(__file__).resolve().parent
repo,out,lib=(Path(s).resolve() for s in sys.argv[1:4])
flavor=sys.argv[4] if len(sys.argv)>4 else 'slim'
if sys.flags.optimize or flavor not in ('batch','slim') or len(sys.argv)>5:
    raise SystemExit('python3 build-engine.py SRC NEW_BUILD_PATH JOIN_A [batch|slim]')
def run(*a):
    sp.run(a,check=True)
def digest(p):
    with p.open('rb') as src:
        return hashlib.file_digest(src,'sha256').hexdigest()
py=sys.executable
run(py,kit/'build-compact.py',repo,out,lib)
variant=out/flavor
run(py,kit/('engine-slim.py' if flavor=='slim' else 'engine-overlay.py'),repo,out/'span',variant)
run(py,kit/'lat-validator.py',repo,variant,out/'uio')
run(py,kit/'task-bell.py',out/'uio',out/'bell','bell')
run(py,kit/'heap-overlay.py',repo,out/'bell',out/'late','late')
run(py,kit/'heap-words.py',repo,out/'late',out/'leaf')
variant=out/'leaf'
os.environ.update(CGO_ENABLED='1', GOAMD64='v1', CGO_CFLAGS='-DSE_XHTTP_LIB_'+digest(lib))
os.chdir(repo/'cmd/bedolaga-caddy')
tags='nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp,se_ready,se_nonblocking'
flags=['-trimpath','-tags',tags,'-modfile=./.se-assets-b0112d1f/late.mod']
testflags=[*flags,'-overlay='+str(variant/'test.json')]
pkgs=['github.com/mholt/caddy-l4/layer4','github.com/mholt/caddy-l4/modules/l4proxy','github.com/mholt/caddy-l4/modules/l4tls']
run('go','vet',*testflags,*pkgs)
if sys.platform.startswith("linux") and sp.check_output(['go','env','GOHOSTARCH']).strip()==b'amd64':
    match='^Test(SE|Ready|PrefetchedStream|Connection_|ProxyFastPath|MatchTLS|SingleClientHello)'
    run('go','test',*testflags,'-count=3','-run',match,*pkgs,'.')
    run('go','test','-race',*testflags,'-count=3','-run',match,*pkgs)
binary=variant/'caddy-se'
run('go','build',*flags,'-overlay='+str(variant/'overlay.json'),'-ldflags','-s -w','-o',binary,'.')
print('SHA256',digest(binary),binary)
