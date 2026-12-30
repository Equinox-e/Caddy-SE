from pathlib import Path
import sys,subprocess,re,tarfile,hashlib,io,json
src,dst=map(Path,sys.argv[1:])
assert subprocess.check_output(['git','-C',str(src),'rev-parse','HEAD'],text=True).strip()=='ce16cbc069a9f5769a71b2b97122c38f142c6ae7'
s=(src/'build-read-buffer.sh').read_text(encoding='utf-8')
use=['Cargo.lock','Cargo.toml','build.sh','build-read-buffer.sh','se_tls.rs','embed.rs','embed.py',*re.findall(r'"\$package/([\w.-]+\.(?:patch|py))"',s), *[p.relative_to(src).as_posix()for p in (src/'src').rglob('*.rs')]]
files=sorted(set(use))
sums={}
with tarfile.open(dst/'origin-kit.tar','w',format=tarfile.USTAR_FORMAT)as t:
 for f in files:
  p=src/f
  assert p.is_file() and not p.is_symlink() and re.fullmatch(r'(?:src/)?[a-zA-Z0-9._-]+',f),f
  data=subprocess.check_output(['git','-C',str(src),'show','HEAD:experimental/xhttp/'+f])
  assert data.replace(b'\r\n',b'\n')==p.read_bytes().replace(b'\r\n',b'\n'),f
  item=tarfile.TarInfo(f);item.mode=0o644;item.size=len(data)
  t.addfile(item,io.BytesIO(data))
  sums[f]=hashlib.sha256(data).hexdigest()
print(len(files),'inputs',hashlib.sha256((dst/'origin-kit.tar').read_bytes()).hexdigest())
(dst/'origin-inputs.json').write_text(json.dumps(sums,indent=2),encoding='utf-8')
