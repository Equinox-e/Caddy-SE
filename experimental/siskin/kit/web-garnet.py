"""Compile additional Caddy HTTP tests from the release overlay, including race detection."""
from pathlib import Path
import hashlib,subprocess as sp,sys,os
root=Path(__file__).resolve().parent
repo=Path(sys.argv[1]).resolve()
cmd=repo/'cmd/bedolaga-caddy'
deps=cmd/'.se-assets-b0112d1f'
slug,engine=sys.argv[2:4]
assert __debug__ and all(k.isalpha() and k.isascii() for k in (slug,engine))
src=root/slug
dst=root/(slug+'web')
dst.mkdir(exist_ok=True)
def sha(f):
 with f.open('rb') as s:return hashlib.file_digest(s,'sha256').hexdigest()
h=(root/(engine+'.sha256')).read_text('ascii').strip()
assert h==sha(root/(engine+'.a'))==sha(deps/('libaolab'+h[:14]+'.a'))
assert (src/'test-local.json').is_file()and (src/'caddy-se').is_file()
os.environ.update(CGO_ENABLED='1', GOAMD64='v2',CGO_CFLAGS='-DSE_XHTTP_LIB_'+h,GOWORK='off')
os.chdir(cmd)
assert sp.check_output(['go','env','GOVERSION']).strip()==b'go1.27.2'
def run(*a):sp.run(a,check=True)
run(sys.executable,root/'webtests.py',repo,slug)
flags=['-trimpath','-tags','nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp,se_ready,se_nonblocking,se_local_rust','-modfile=./.se-assets-b0112d1f/'+slug+'web.mod','-overlay='+str(src/'test-local.json')]
pkg='github.com/caddyserver/caddy/v2/modules/caddyhttp'
# Go vet reads import "C" inputs outside the compiler overlay. Use a
# separate mirror of the core module for vet, then run tests against the
# original module with the same overlay that built the frontend.
import json,shutil
core=repo/'caddy-core'
root_copy=deps/('vet-'+slug)
shadow=root_copy/'caddy-core'
assert not any(f.is_symlink() for f in core.rglob('*'))
if not shadow.exists():
 shutil.copytree(core,shadow,copy_function=shutil.copyfile,ignore=shutil.ignore_patterns('.git'))
lib=root_copy/'cmd/bedolaga-caddy/.se-assets-b0112d1f'/('libaolab'+h[:14]+'.a')
lib.parent.mkdir(parents=True,exist_ok=True)
if not lib.exists():shutil.copyfile(root/(engine+'.a'),lib)
assert sha(lib)==h
table=json.loads((src/'test-local.json').read_bytes())['Replace']
other={}
for filename,target in table.items():
 orig=Path(filename)
 if not orig.is_relative_to(core):
  other[filename]=target
  continue
 assert target and Path(target).is_file()
 f=shadow/orig.relative_to(core)
 if f.is_file():assert orig.exists() and sha(f)==sha(orig) or sha(f)==sha(Path(target))
 shutil.copyfile(target,f)
 assert sha(f)==sha(Path(target))
assert sha(shadow/'modules/caddyhttp/site_linux.go')==sha(src/'site_linux.go')
ov=dst/'check-web.json'
ov.write_text(json.dumps({'Replace':other},indent=2))
old='replace github.com/caddyserver/caddy/v2 => ../../caddy-core'
mod=(deps/(slug+'web.mod')).read_text('utf-8-sig')
assert mod.count(old)==1
out=deps/(slug+'vet.mod')
out.write_text(mod.replace(old,'replace github.com/caddyserver/caddy/v2 => ./.se-assets-b0112d1f/vet-'+slug+'/caddy-core'),encoding='utf-8',newline='\n')
shutil.copyfile(deps/(slug+'web.sum'),deps/(slug+'vet.sum'))
run('go','vet',*flags[:3],'-modfile=./.se-assets-b0112d1f/'+out.name,'-overlay='+str(ov),pkg)
print('web vet passed',flush=True)
kit=root
os.environ.update(SE_ELF_RELINK=str(kit/'zig-garnet.py'),SE_ELF_PYTHON=sys.executable)
tool=kit/'garnet-link'/('link.exe' if os.name=='nt' else 'link')
wrap=repo/'experimental/startup-layout/toolexec.py'
assert tool.is_file() and wrap.is_file()
if os.name=='nt':assert sha(tool)=='afc8d4d7c540067becdafc43286cf46f2ac311296283c056a208d59b46f5a1c0'
assert all('"' not in str(f)for f in [tool,wrap,sys.executable])
wrapper=' '.join('"'+str(f)+'"'for f in [sys.executable,wrap,tool])
flags.insert(1,'-toolexec='+wrapper)
print("SE layout linker",sha(tool),flush=True)
for extra,n in [([],'verify'),(['-race'],'detect')]:
 run('go','test','-c','-vet=off',*flags,*extra,'-ldflags','-s -w','-o',dst/n,pkg)
 print(n,sha(dst/n),flush=True)
