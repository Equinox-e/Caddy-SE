from pathlib import Path
import json,shutil,hashlib,sys
def main(repo,dest,slug):
 assert __debug__ and slug.isalpha()
 cmd=repo/'cmd/bedolaga-caddy'
 mods=cmd/'.se-assets-b0112d1f'
 orig=repo/'caddy-l4'
 copy=mods/('l4-'+slug)
 assert (orig/'go.mod').is_file() and (mods/'flow.mod').is_file()
 assert not copy.exists() and not any(p.is_symlink()for p in orig.rglob('*'))
 shutil.copytree(orig,copy,ignore=shutil.ignore_patterns('.git'),copy_function=shutil.copyfile)
 mod=(mods/'late.mod').read_text('utf-8-sig')
 old='replace github.com/mholt/caddy-l4 => ../../caddy-l4'
 assert mod.count(old)==1
 m=mods/(slug+'.mod')
 assert not m.exists()
 m.write_bytes(mod.replace(old,'replace github.com/mholt/caddy-l4 => ./.se-assets-b0112d1f/'+copy.name).encode())
 shutil.copyfile(mods/'flow.sum',mods/(slug+'.sum'))
 for t in ('overlay','test'):
  u=json.loads((dest/(t+'.json')).read_bytes())
  new={}
  for k,v in u['Replace'].items():
   path=Path(k).resolve()
   if path.is_relative_to(orig):
    target=copy/path.relative_to(orig)
    if path.name=='se_batch_linux.go':
     assert target.parent==copy/'modules/l4proxy'
     assert target.is_file() or not target.exists()
     if not target.exists():
      with target.open('xb') as f:f.write(Path(v).read_bytes())
     assert target.read_bytes()==Path(v).read_bytes()
     continue
    path=target
   new[str(path)]=v
  u['Replace']=new
  (dest/(t+'-local.json')).write_text(json.dumps(u,indent=2))
if __name__=='__main__':main(*[Path(p).resolve()for p in sys.argv[1:3]],sys.argv[3])


