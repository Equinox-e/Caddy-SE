from pathlib import Path
import hashlib,json,os,shutil,subprocess as sp,sys
kit,repo=(Path(p).resolve() for p in sys.argv[1:])
src=kit/'siskin'
archive=kit/'siskinlegacy.a'
def sha(p):
 with open(p,'rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
assert sha(src/'caddy-se')=='ca6ea2afde1cbbe09000b8bfbe38850b74a43e197561e01dfc49b352af040031'
assert sp.check_output(['git','-C',repo,'rev-parse','HEAD']).strip()==b'ce16cbc069a9f5769a71b2b97122c38f142c6ae7'
assert not sp.check_output(['git','-C',repo,'status','--porcelain']).strip()
assert sp.check_output(['go','env','GOVERSION']).strip()==b'go1.27.2'
dst=kit/'sandpiper'
dst.mkdir(exist_ok=True)
cmd=repo/'cmd/bedolaga-caddy';assets=cmd/'.se-assets-b0112d1f'
h=sha(archive)
old=sha(kit/'siskin.a')
assert h=='1e011073d926df80d6bbc34ac5422c4de680b3416b7fb6d0995428470fbfb15c'
assert old=='8acf28a75bfd1ee4612299c5374567a5f35a9d814e3a70d6ac471f615c902d4c' and h!=old
lib=assets/('libaolab'+h[:14]+'.a')
if not lib.exists():shutil.copyfile(archive,lib)
assert sha(lib)==h
data=json.loads((src/'overlay.json').read_bytes())
found=[]
for k,v in data['Replace'].items():
 p=Path(v)
 assert p.is_file()
 if p.name in ('se_xhttp.go','site_linux.go'):
  found.append(p.name)
  code=p.read_bytes()
  assert code.count(old[:14].encode())==1
  dest=dst/p.name
  dest.write_bytes(code.replace(old[:14].encode(),h[:14].encode()))
  data['Replace'][k]=str(dest)
assert len(found)==2
from patch31 import patch
patch(dst,repo,data)
(dst/'overlay.json').write_text(json.dumps(data),encoding='utf-8')
os.environ.update(CGO_ENABLED='1', GOAMD64='v1',CGO_CFLAGS='-DSE_XHTTP_LIB_'+h,GOWORK='off')
os.chdir(cmd)
base=(kit/'build-siskin.py').read_text('utf-8-sig')
script=base[base.index('flags=['):base.index('if name.endswith')]
assert 'go' in script and 'tool=kit' in script
def run(*a):sp.run(a,check=True)
exec(script)
assert b'GOAMD64=v1' in binary.read_bytes() and b'GOAMD64=v2\n' not in binary.read_bytes()
print(h,'public base signature unchanged',sha(src/'caddy-se'),flush=True)
