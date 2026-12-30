"""Create a dedicated checkout with the exact embedded input used by 4fbfb6a0."""
from pathlib import Path
import hashlib,sys,subprocess as sp
def clone(repo,work):
 assert __debug__ and (repo/'.git').is_dir() and not work.exists() and not work.is_symlink()
 assert work.parent.resolve()==work.parent and work.parent.is_dir()
 base='ce16cbc069a9f5769a71b2b97122c38f142c6ae7'
 rel='cmd/bedolaga-caddy/router.env'
 blob=sp.check_output(['git','-C',repo,'show',base+':'+rel])
 assert b'\r' not in blob and len(blob)==1836
 sp.run(['git','-c','core.longpaths=true','-c','core.autocrlf=false','clone','--quiet','--local','--no-checkout','--no-hardlinks','--no-tags',repo,work],check=True)
 assert work.resolve()==work and (work/'.git').is_dir()
 for k,v in [('core.longpaths','true'),('core.autocrlf','false')]:
  sp.run(['git','-C',work,'config','--local',k,v],check=True)
 f=work/'.git/info/attributes'
 assert not f.is_symlink() and f.parent.resolve()==f.parent
 with f.open('xb') as z:z.write((rel+' text eol=crlf\n').encode('ascii'))
 sp.run(['git','-C',work,'checkout','--detach','--quiet',base],check=True)
 assert not sp.check_output(['git','-C',work,'status','--porcelain']).strip()
 p=work/rel
 data=p.read_bytes()
 assert not p.is_symlink() and data==blob.replace(b'\n',b'\r\n')
 h=hashlib.sha256(data).hexdigest()
 assert h=='3c39dfa133f8acd75d04ee80636d3c941276d810dfff902f9798921c3fc9d769'
 print('Source tree ready',base,rel,'CRLF',len(data),h)
if __name__=='__main__':clone(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).absolute())
