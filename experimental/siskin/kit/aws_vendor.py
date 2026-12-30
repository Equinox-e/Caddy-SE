from urllib.request import urlopen
import json
def load(n,v=None):
 p=n[:2]+'/'+n[2:4]+'/'+n if len(n)>=4 else ('3/'+n[0]+'/'+n if len(n)==3 else '2/'+n)
 with urlopen('https://index.crates.io/'+p,timeout=12) as res:rows=res.read().decode().splitlines()
 return next(a for a in map(json.loads,reversed(rows)) if not a['yanked'] and (v is None or a["vers"]==v))


from pathlib import Path,PurePosixPath
import hashlib,io,tarfile,gzip,os,sys
assert __debug__
VERSIONS={'aws-lc-rs':'1.20.0','aws-lc-sys':'0.48.0','cmake':'0.1.58','dunce':'1.0.5','pkg-config':'0.3.34','jobserver':'0.1.32'}
home=Path(__file__).parent.resolve()
cache=home/'cargo-cache'
cache.mkdir(exist_ok=True)
assert cache.resolve()==cache and not cache.is_symlink()
pins=home/'aws-checksums.json'
expected=json.loads(pins.read_text())if pins.is_file()else {}
def sha(blob):return hashlib.sha256(blob).hexdigest()
def get(n,v):
 name=n+'-'+v
 f=cache/(name+'.crate')
 if name in expected:
  assert len(expected[name])==64
 else:
  assert not pins.exists()
  entry=load(n,v)
  assert entry['name']==n and entry['vers']==v and not entry['yanked']
  expected[name]=entry['cksum']
 if not f.exists():
  with urlopen('https://static.crates.io/crates/'+n+'/'+name+'.crate',timeout=48)as r:
   assert r.geturl().startswith('https://static.crates.io/')
   data=r.read(38000000)
   assert sha(data)==expected[name]
  with f.open('xb') as z:z.write(data)
 assert sha(f.read_bytes())==expected[name]
 print(name,expected[name],f.stat().st_size,flush=True)
 return f
sources=[get(n,v) for n,v in VERSIONS.items()]
if not pins.exists():
 with pins.open('x')as f:json.dump(expected,f,indent=2,sort_keys=True)
assert set(expected)==set(p.stem for p in sources)
def add(t,name,data,mode):
 k=tarfile.TarInfo(name)
 k.mode=mode;k.size=len(data);k.uid=k.gid=k.mtime=0
 t.addfile(k,io.BytesIO(data))
out=home/'aws-vendor.tgz'
with io.BytesIO()as bundle:
 with gzip.GzipFile(fileobj=bundle,mode='wb',mtime=0,compresslevel=5)as gz,tarfile.open(fileobj=gz,mode='w:')as t:
  for source in sources:
   files={}
   with tarfile.open(source) as x:
    for m in sorted(x.getmembers(),key=lambda m:m.name):
     k=PurePosixPath(m.name)
     assert k.parts[0]==source.stem and '..' not in k.parts and chr(92) not in m.name and str(k)==m.name.rstrip('/')
     if m.isdir():continue
     assert m.isfile() and m.size<15000000,(m.name,m.type,m.size)
     s=k.relative_to(source.stem).as_posix()
     assert s not in files and s!='.cargo-checksum.json'
     data=x.extractfile(m).read()
     files[s]=sha(data)
     add(t,m.name,data,0o755 if m.mode&0o111 else 0o644)
   assert 'Cargo.toml' in files
   print(source.stem,len(files))
   add(t,source.stem+'/.cargo-checksum.json',json.dumps({'package':expected[source.stem],'files':files},sort_keys=True).encode(),0o644)
 data=bundle.getvalue()
 if out.exists():assert out.read_bytes()==data
 else:
  with out.open('xb')as f:f.write(data)
 print('vendor',sha(data),len(data),flush=True)
