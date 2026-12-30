"""Build the experimental single-process Caddy SE from a clean ce16cbc checkout.

Usage: python3 build.py /path/to/checkout /path/to/new-build-directory /path/to/join.a
Use the static library produced from the same checkout by build-origin.sh.
The upstream Go module cache and repository sources are never patched.
"""
import hashlib,json,os,shutil,subprocess as sp,sys
from pathlib import Path
src=Path(__file__).resolve().parent
repo,out=map(lambda p:Path(p).resolve(),sys.argv[1:3])
base="ce16cbc069a9f5769a71b2b97122c38f142c6ae7"
cmd=repo/"cmd/bedolaga-caddy"
exp=repo/"experimental/xhttp"
archive=Path(sys.argv[3]).resolve()
os.chdir(cmd)
def get(*args):
 return sp.check_output(args,encoding='utf-8').strip()
def run(*args):
 sp.run(args,check=True)
def digest(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
if sys.flags.optimize:raise SystemExit("use Python without -O")
if out.is_relative_to(repo) or out.exists():raise SystemExit("choose a new output directory outside the checkout")
if get('git','rev-parse','HEAD')!=base or get('git','status','--porcelain'):raise SystemExit("expected clean ce16cbc checkout")
if get('go','env','GOOS','GOARCH').splitlines()!=['linux','amd64']:raise SystemExit("target must be linux/amd64")
if get('go','env','GOVERSION')!='go1.27.2':raise SystemExit("validated with Go 1.27.2")
digestlib=digest(archive)
expected=(archive.parent/(archive.name+'.sha256')).read_text().split()[0]
if expected!=digestlib:raise SystemExit('archive changed after build')
print('linked library',digestlib)
os.environ.update(CGO_ENABLED='1',GOAMD64='v1',CGO_CFLAGS='-DSE_XHTTP_LIB_'+digestlib)
assets=Path(".se-assets-b0112d1f")
if assets.is_symlink() or assets.exists():raise SystemExit("existing build inputs, use a fresh checkout")
out.mkdir()
assets.mkdir()
tags='nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp,se_ready,se_nonblocking'
py=sys.executable
run(py,exp/'defer-markdown.py',assets,tags)
run(py,exp/'defer-text.py',assets)
for ext in ('mod','sum'):
 shutil.copyfile(assets/('assets.'+ext),assets/('gate.'+ext))
run(py,src/'gate-cm.py',assets)
shutil.copyfile(src/'mem-cache_test.go',assets/'cm/gate_cache_test.go')
run(py,src/'mux-fresh.py',out,repo,assets)
shortname='aolab'+digestlib[:14]
copied=assets/('lib'+shortname+'.a')
shutil.copyfile(archive,copied)
assert digest(copied)==digestlib
source=cmd/'se_xhttp.go'
body=source.read_text(encoding="utf-8")
old='-L${SRCDIR} -lse_xhttp '
assert body.count(old)==1
binding=out/'bridge.go'
binding.write_bytes(body.replace(old,'-L${SRCDIR}/.se-assets-b0112d1f -l'+shortname+' ').encode())
for which in ('test.json','overlay.json'):
 o=out/which
 u=json.loads(o.read_text())
 assert str(source) not in u['Replace']
 u['Replace'][str(source)]=str(binding)
 o.write_text(json.dumps(u))
flags=['-trimpath','-tags',tags,'-modfile=./'+assets.as_posix()+'/gate.mod']
testflags=[*flags,'-overlay='+str(out/'test.json')]
pkgs=['github.com/mholt/caddy-l4/layer4','github.com/mholt/caddy-l4/modules/l4proxy','github.com/mholt/caddy-l4/modules/l4tls']
run('go','vet',*testflags,*pkgs)
if sys.platform.startswith("linux") and get('go','env','GOHOSTARCH')=="amd64":
 run('go','test',*testflags,'-count=3','-run','^Test(SE|Ready|PrefetchedStream|Connection_|ProxyFastPath)',*pkgs,'github.com/caddyserver/certmagic','.')
 run('go','test','-race',*testflags,'-count=3','-run','^Test(SE|Ready|PrefetchedStream|Connection_|ProxyFastPath)',*pkgs[:2])
else:
 run('go','test','-c','-race',*testflags,'-ldflags','-s -w','-o',out/'layer.test',pkgs[0])
run('go','build',*flags,'-overlay='+str(out/'overlay.json'),'-ldflags','-s -w','-o',out/'unified','.')
print('SHA256',digest(out/'unified'))
print('Generated inputs retained in',assets.resolve())