"""Prepare one pinned engine in an empty subfolder of an isolated build root.
Run from /tmp inside a fresh isolated Linux builder after preparing spool and registry.
Use the pinned toolchain and crate hashes. No installation or service activation.
"""
from pathlib import Path
import hashlib,os,subprocess as sp,sys,shutil,tarfile,platform
assert __debug__
code=Path(__file__).parent.resolve()
here=Path.cwd().resolve()
def sha(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def same(p,h):
 assert p.is_file()and not p.is_symlink()and sha(p)==h,(p,h)
def run(*a,wd=None,env=None):
 sp.run(a,check=True,cwd=wd,env=env)
def script(name,directory):run(sys.executable,code/name,wd=directory)
def main(name,prepare=False):
 assert name in ('credit','hybrid','swift','reserve','lane','gust','weave','brook')
 origin=here/'spool'
 src=here/name
 assert origin.is_dir() and not src.exists()
 assert (here/'registry/registry/cache').is_dir()
 assert not origin.is_symlink() and not any(p.is_symlink() for p in origin.rglob('*'))
 same(origin/'src/direct.rs','cfc0abac25ff3f2a246c1c2679574de61a69b2cb4ff8cb0bf47c4b0782a69563')
 same(origin/'src/lib.rs','dc6fcc32065dc122a53307794668575c6e7d9b852351a7fc382b6af8377ff72d')
 shutil.copytree(origin,src)
 direct=src/'src/direct.rs'
 script('credit.py',src)
 with direct.open('ab') as f:f.write((code/'credit_tests.rs').read_bytes().replace(b'\r\n',b'\n')+b'\n')
 same(direct,'0156c1c73c201cf30730e16f5497d6485ae0b8db3fede4a16cf3b988afb58dca')
 if name!='credit':
  script('hybrid.py',src)
  script('hybrid_audit.py',src)
  same(src/'src/front.rs','d8674bb799db452a8d4c06ff3394f42988d3cea4a00ab1b760e148a5a261e3a0')
 if name in ('swift','reserve','lane','gust','weave','brook'):
  script('swift.py',src)
  same(direct,'b85566e85cdb6e3a03f6ca4fd7391fc55d298a62e186abda0eb35d1ac401e527')
 if name in ('reserve','lane','gust','weave','brook'):
  script('reserve.py',src)
  same(src/'src/lib.rs','776f4ff3eb43ad340771fed0382fe21c9d6912d5ce9b39832a8489c810347ad3')
  same(src/'src/se_tls.rs','3339eb40a6b080840fe98c1e6f9560a6ab8c846a5974e0c0261a2c3199ab3fd6')
  if name in ('lane','gust','weave','brook'):
   script('lane.py',src)
   same(src/'src/site.rs','e4b3ff681449f926caa28c9dfcf40c5dab7bc594607f35c2414d8e1f899e6753')
   if name in ('gust','weave','brook'):
    script('gust.py',src)
    same(src/'src/site.rs','e1320cf6b952de3be32df64494f6e8c038a15afe71f1bf5e62580d58ecf24056')
   if name in ('weave','brook'):
    script('weave.py',src)
    same(direct,'11ffd377f9c57cf358e20230a186cab14742cdf7416017db972a40363a2d184f')
   if name=='brook':
    script('prism_patch.py',src)
    same(direct,'a77e2624fcbfcc22fc5d9077577cda0d2923132880916eb1f748d15495a6b4d9')
    same(src/'src/tun_stream.rs','b78d4b1e7ad30a4521c06500ba65317cd2f4a4680e3b53ab5dcb61ea02416690')
    script('brook_plan.py',src)
    same(src/'src/lib.rs','50d9a535ad5dc6c4415e03c67cb9661be58ee174696da87e3554cb2a500d53b0')
    same(src/'src/direct.rs','4d8f578072b0410aab2635321f9d67c1188e1455939530d2e0171f49456dcfb0')
    same(src/'src/front.rs','aedbd4e1b9a502f487667fc10a3fbb0f65b37dc2326e3c871d4aebad771d31b3')
    same(src/'src/tun_stream.rs','b78d4b1e7ad30a4521c06500ba65317cd2f4a4680e3b53ab5dcb61ea02416690')
 if name=='brook':
  import siskin_rust
  originals={fn:(src/fn).read_bytes() for fn in siskin_rust.original}
  cooked=siskin_rust.apply(originals)
  expected_src={"src/direct.rs":"2076cbe4f019fd0421e4803deb672f152d2915f633911e0a7d8e8ba99bd27e9d","src/lib.rs":"0bc00122f4a536684ec26ac6d87a4bd23b7342829ec7551f58fd74f5ec1d06e4","src/front.rs":"64c79628754b61c80d0c4125377bcf7c9dba1914aea5f1ff6f93a6f09fec45a9","src/se_tls.rs":"8b79240759e6f15d472afa7f1fdc1157ffce042403108a4457d0aeea56ca69b8","h2/src/codec/framed_write.rs":"5b81026a79907c60efe5b072d5240e0826cd8b941d6f06c7e6722398267ffb63","h2/src/proto/streams/prioritize.rs":"2ecb6da537b3dcf63cbbde2dfed665c554cf2fc22559b8561e94813c53921e0e"}
  expected_src.update({'se_io.rs':'81368b68d2cb9f0489ae4084add926e3d60e953736ee82fed2b534e5e7effc84','io_test.rs':'0deeba12363ec1934ac192ff05eb324e8afa533315c8b206fabdc96d7bee972e'})
  assert set(cooked)==set(expected_src)
  for fn,b in cooked.items():
   dst=src/fn
   assert dst.is_file()and not dst.is_symlink()and dst.resolve().is_relative_to(src)
   assert hashlib.sha256(b).hexdigest()==expected_src[fn]
   dst.write_bytes(b)
 if prepare:
  print('Verified source stages only',name)
  return
 assert sys.platform=='linux' and platform.machine()=='x86_64'
 assert sp.check_output(['rustc','--version']).split()[1]==b'1.85.1'
 target=here/'target'
 assert not target.exists()
 env=dict(os.environ,CARGO_HOME=str(here/'registry'),CARGO_NET_OFFLINE='true',CARGO_TARGET_DIR=str(target),CARGO_BUILD_JOBS='3')
 env.pop('RUSTFLAGS',None)
 env.pop('CARGO_ENCODED_RUSTFLAGS',None)
 if name not in ('credit','hybrid'):
  cpus=[set(l.split(':',1)[1].split())for l in Path('/proc/cpuinfo').read_text().splitlines()if l.startswith('flags')]
  assert cpus and all(set('pni ssse3 sse4_1 sse4_2 cx16 popcnt lahf_lm'.split())<=v for v in cpus)
  env['RUSTFLAGS']='-C target-cpu=x86-64-v2'
 if name!='credit':
  vendor=here/'vendor'
  vendor.mkdir(mode=0o700)
  aws=code/'aws-vendor.tgz'
  same(aws,'c47196d67b13204899077afb2a991b3e179ccb5546799951aa46ee5deff67411')
  with tarfile.open(aws) as t:t.extractall(vendor,filter='data')
  lock='reserve-cargo.lock' if name in ('reserve','lane','gust','weave','brook') else 'hybrid-Cargo.lock'
  shutil.copyfile(code/lock,src/'Cargo.lock')
  if name in ('reserve','lane','gust','weave','brook'):
   p,=list((here/'registry/registry/cache').glob('*/rustls-0.23.49.crate'))
   same(p,'4f50569e424c72a5b49c9f321ca3ecde65f8eb362d4e4c97d651575eb6bec11f')
   with tarfile.open(p)as t:t.extractall(vendor,filter='data')
   io=vendor/'rustls-0.23.49/src/msgs/deframer/buffers.rs'
   same(io,'48bb18eff4e5859ec56aba8910488a791457afabc79feba0b09375e11bcca459')
   same(src/'se_io.rs','81368b68d2cb9f0489ae4084add926e3d60e953736ee82fed2b534e5e7effc84')
   shutil.copyfile(src/'se_io.rs',io)
   run('rustc','--edition','2021','--test','--cfg','feature="std"','io_test.rs','-o',here/'io-test',wd=src,env=env)
   testenv=dict(env)
   testenv.pop('CADDY_SE_EXPERIMENT_TLS_SLAB',None)
   run(here/'io-test','--test-threads=1',wd=src,env=testenv)
   for v in ('0','1','4','8'):run(here/'io-test','--test-threads=1',wd=src,env=dict(testenv,CADDY_SE_EXPERIMENT_TLS_SLAB=v))
 flags=['--lib','--release','--offline','--locked','--features','se-tls']
 run('cargo','build',*flags,wd=src,env=env)
 obj=target/'release/libse_xhttp.a'
 env.update({'CADDY_SE_EXPERIMENT_'+k:v for k,v in dict(XHTTP_READY_FRAMES='8',H2_ORIGIN_JOIN_32='1',XHTTP_INITIAL_KIB='512',ORIGIN_RUN='1',H2_GRPC_KIB='256',H2_GRPC_BATCH='1').items()})
 for extra in [{},{'CADDY_SE_EXPERIMENT_H2_GRPC_BATCH':'0'}]:
  run('cargo','test',*flags,'--','--test-threads=1',wd=src,env={**env,**extra})
 if name in ('reserve','lane','gust','weave','brook'):
  for v in ('1','4','8'):
   run('cargo','test',*flags,'--','--test-threads=1',wd=src,env=dict(env,CADDY_SE_EXPERIMENT_TLS_SLAB=v,CADDY_SE_EXPERIMENT_TLS_WRITEV='1'))
 if name in ('weave','brook'):
  for v in ('1','2','3'):
   run('cargo','test',*flags,'--','--test-threads=1',wd=src,env=dict(env,CADDY_SE_EXPERIMENT_H2_JOIN_UPDATES=v))
 if name=='brook':
  for mode in ('0','1'):
   run('cargo','test',*flags,'--','--test-threads=1',wd=src,env=dict(env,CADDY_SE_EXPERIMENT_READY_BLOCK='1',CADDY_SE_EXPERIMENT_READY_READ='1',CADDY_SE_EXPERIMENT_IO_REPORT=mode))
  for mode in ('1','2'):
   run('cargo','test',*flags,'--','--test-threads=1',wd=src,env=dict(env,CADDY_SE_EXPERIMENT_GRPC_BLOCK=mode))
  name='siskin'
 expected=(code/(name+'.sha256')).read_text().strip()
 print('archive',sha(obj),'expected',expected)
 same(obj,expected)
 dest=code/(name+'.a')
 if dest.exists():same(dest,expected)
 else:
  with dest.open('xb') as f,obj.open('rb')as a:shutil.copyfileobj(a,f)
 same(dest,expected)
if __name__=='__main__':
 assert len(sys.argv)==2 or(len(sys.argv)==3 and sys.argv[2]=='--prepare-only')
 assert sys.argv[1]=='siskin'
 main('brook',len(sys.argv)==3)
