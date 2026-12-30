#!/usr/bin/env python3
"""Replay isolated Caddy SE pairs on an otherwise idle Linux test machine."""
import argparse,hashlib,json,os,re,secrets,shutil,stat,subprocess,sys
from pathlib import Path
if not __debug__ or not sys.flags.isolated:raise SystemExit('Use python3 -I run.py (no -O)')
HERE=Path(__file__).resolve().parent
XRAY='64d46afb80adea1bf97a0d467e83f4a9ac1ebd0995891e84bca3f1a1d1affb1d'
NGINX='nginx@sha256:5cb45c65713151f856f6b64f6a9b6a96b74d6a10709a7aa18919a444fd00bffa'
IMAGE='b1f760c0e8aa85ad14206b5ce36df2b1a2f59339debba8d5bf5ca5a2b4456d1d'
ENV={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LANG':'C','LC_ALL':'C','HOME':'/root'}
def sha(f):
 with f.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()
def util(*argv):
 return subprocess.check_output(argv,timeout=12,env=ENV,stderr=subprocess.DEVNULL,text=True).strip()

def settings(window,scheduler,ingress,free,cmd):
 assert window in ('stock','grpc','shared','large') and scheduler in ["process","ordinary","h2","h2-vision","h2-trojan","h2-l4","front","front-vision","front-trojan"]
 assert all(type(v)is bool for v in (ingress,free,cmd))
 flags=[]
 if window in ('grpc','shared','large'):flags.append('H2_GRPC_POOL_KIB=1024')
 if window in ('shared','large'):flags.append('H2_XHTTP_POOL_KIB=1024')
 if window=='large':flags.append('H2_GRPC_KIB=512')
 codes={'h2':2,'h2-vision':7,'h2-trojan':7,'h2-l4':3,'front':9,'front-vision':13,'front-trojan':13}
 if scheduler in codes:flags.append('EVENT_BATCH='+str(codes[scheduler]))
 if scheduler in codes and codes[scheduler]in (7,13):
  key=scheduler.split('-')[-1]
  assert key in ('vision','trojan')
  flags.append('BATCH_PATH=/tmp/l4/'+key+'.sock')
 if ingress:flags+=['INHERIT_KEEPALIVE=1','COMPACT_PP2=1']
 if free:flags.append('BOOT_RELEASE=2')
 if cmd:flags.append('BOOT_RUN=1')
 return ['CADDY_SE_EXPERIMENT_'+f for f in flags]

def validate_settings(report):
 assert __debug__ and type(report['tun_stream'])is bool
 cfg=report['settings']
 window,policy,ingress,free,cmd=cfg
 expected=settings(*cfg)
 assert len(report['samples'])==2
 for pair in report['samples']:
  assert len(pair)==2 and sum(x['kind']=='S'for x in pair)==1
  for v in pair:
   cand=v['kind']=='S'
   assert v['selected']==(expected if cand else [])
   assert v['executors']==(policy if cand else 'ordinary')
   batch=cand and (policy=='process'or policy.startswith('front'))
   assert v['front_sched']==([3,0,100]if batch else [0,0,100])
   ev=v['events']
   assert len(ev)>=4
   target=0
   if cand:
    if policy in ('front','h2-l4'):target=2
    if policy.endswith(('-vision','-trojan')):target=1
   reached=0
   for normal,bat,native,bnative in ev:
    assert all(type(t)is int and t>=0 for t in (normal,bat,native,bnative))
    assert normal>=1 and bat<=normal
    changed=normal-bat if batch else bat
    assert 0<=changed<=target
    if changed==target:reached+=1
    assert native in (0,1) and (cand or native==0)
    if cand and (policy.startswith('h2')or policy.startswith('front')):assert native==1
    assert bnative==(native if cand and policy!='ordinary'else 0)
   assert reached>=len(ev)//2
   assert v['credit']==((512 if window=='large'else 256)*1024 if cand and window!='stock'else 0)
   assert v['tun_started']==(cand and report['tun_stream'])


def verify_source():
 files={}
 for line in (HERE/'SHA256SUMS').read_text('ascii').splitlines():
  h,n=line.split('  ')
  assert re.fullmatch('[A-Za-z0-9._-]+',n)and n not in ('.','..')and n not in files
  f=HERE/n
  assert f.resolve()==f and f.is_file()and sha(f)==h,n
  files[n]=h
  if n.endswith('.py'):compile(f.read_bytes(),n,'exec')
 assert all(n in files for n in ('run.py','suite.py','assess.py','plans.json','check.go','probe.go'))
 return files
def plan():
 names=json.loads((HERE/'plans.json').read_bytes())
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--profile',choices=sorted(names),default='wide-stream')
 p.add_argument('--reference',choices=('nginx','caddy'),default='nginx')
 p.add_argument('--bin',type=Path,default=HERE/'bin')
 p.add_argument('--candidate',default='candidate',help='SE executable file name within --bin')
 p.add_argument('--scratch',type=Path,default=Path('/opt'),help='Root-owned working directory below /opt')
 p.add_argument('--run',action='store_true',help='Start both permutations in isolated namespaces')
 p.add_argument('--tun-stream',action='store_true',help='Opt in to the byte stream mode only for the synthetic Xray /grpc/Tun')
 p.add_argument('--window',choices=['stock','grpc','shared','large'],default='stock')
 p.add_argument('--scheduler',choices=["process","ordinary","h2","h2-vision","h2-trojan","h2-l4","front","front-vision","front-trojan"],default='process')
 p.add_argument('--ingress',action='store_true',help='Opt in to listener options and the compact PPv2 header')
 p.add_argument('--boot-run',action='store_true',help='Use the foreground run command tree if the candidate implements it')
 p.add_argument('--release-startup',action='store_true',help='Request one startup memory release if the binary supports it')
 args=p.parse_args()
 args.settings=[args.window,args.scheduler,args.ingress,args.release_startup,args.boot_run]
 if args.scheduler not in ('process','ordinary','h2') and args.profile not in ('wide-stream','wide-packet','fast-stream','fast-packet'):
  p.error('Choose a wide or fast four-route profile for an L4 event policy')
 if args.window!='stock' and args.profile not in ('wide-stream','wide-packet','fast-stream','fast-packet','low-stream','low-packet','low-grpc'):
  p.error('Choose a profile containing gRPC when testing credit')
 if args.scheduler=='h2' and args.profile in ('low-held','low-vision'):
  p.error('Choose a profile with HTTP/2 when testing the H2 thread')
 if args.tun_stream and args.profile not in ('wide-stream','wide-packet','fast-stream','fast-packet','low-stream','low-packet','low-grpc'):
  p.error('Choose a profile containing a gRPC byte stream')
 files=verify_source()
 selected=names[args.profile]
 ref='N'if args.reference=='nginx'else'C'
 cases=[selected['argv']+pair for pair in selected['order']if ref in pair]
 assert len(cases)==2 and cases[1][-2:]==cases[0][-2:][::-1]
 return args,ref,cases,files
def verify_bin(f):
 assert f.is_absolute() and f.is_file() and not f.is_symlink() and f.resolve()==f
 assert (f.stat().st_mode&(stat.S_ISUID|stat.S_ISGID|0o022))==0
 assert f.stat().st_uid==0
 with f.open('rb') as fp:
  data=fp.read(20)
 assert data.startswith(b'\x7fELF\x02\x01') and data[18:20]==b'\x3e\x00',f.name
 return sha(f)
def readings():
 base=Path('/proc/sys/net')
 def val(s):return int((base/s).read_text())
 assert val('core/somaxconn')>=511 and val('ipv4/tcp_max_syn_backlog')>=768
 assert shutil.disk_usage('/opt').free>=700*1024**2
 available=int(re.search(r'^MemAvailable:\s+(\d+)',Path('/proc/meminfo').read_text(),re.M)[1])
 assert available>=4000000
 ct={}
 if (base/'netfilter/nf_conntrack_count').exists():
  ct=dict(used=val('netfilter/nf_conntrack_count'),limit=val('netfilter/nf_conntrack_max'))
  assert ct['limit']-ct['used']>8000
 names=('TcpExtListenOverflows','TcpExtListenDrops','TcpExtTCPReqQFullDrop','TcpExtTCPBacklogDrop','TcpExtTCPMemoryPressures','TcpExtTCPAbortOnMemory')
 lines=util('nstat','-az',*names).splitlines()
 errors={k:int(n)for k,n,*_ in (l.split()for l in lines if l.startswith('Tcp'))}
 assert sorted(errors)==sorted(names)
 return dict(available_kib=available,conntrack=ct,errors=errors,somaxconn=val('core/somaxconn'),syn_backlog=val('ipv4/tcp_max_syn_backlog'))
def preflight(args,ref):
 assert sys.platform=='linux' and os.uname().machine=='x86_64' and os.geteuid()==0,'Requires a dedicated Linux amd64 machine and root'
 assert Path('/opt').resolve()==Path('/opt') and Path('/opt').stat().st_uid==0 and not Path('/opt').stat().st_mode&0o022
 assert set(range(1,9))<=os.sched_getaffinity(0) and len(os.sched_getaffinity(0))>=9
 assert Path('/sys/fs/cgroup/cgroup.controllers').exists() and any(f.is_file() for f in Path('/sys/fs/cgroup').glob('*.slice/memory.peak'))
 flags=next(line.split(':',1)[1].split()for line in Path('/proc/cpuinfo').read_text().splitlines()if line.startswith('flags'))
 assert {'sse4_1','sse4_2','ssse3','popcnt','cx16','pni','lahf_lm'}<=set(flags)
 assert 'HTTP2' in util('curl','-V')
 assert util('docker','info','--format','{{.CgroupDriver}}')=='systemd'
 assert util('docker','image','inspect','--format','{{.Architecture}}',NGINX)=='amd64'
 names=['candidate','xray','check','probe']+(['stock']if ref=='C'else [])
 assert re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}',args.candidate) and args.candidate not in ('xray','stock','check','probe')
 binaries={n:args.bin.resolve()/(args.candidate if n=='candidate'else n) for n in names}
 sums={k:verify_bin(v)for k,v in binaries.items()}
 assert sums['xray']==XRAY,'Use the same stock Xray Linux amd64 release'
 assert args.bin.resolve().stat().st_uid==0 and args.bin.resolve().stat().st_mode&0o022==0
 for n in ('bash','ip','nstat','docker','systemd-run','openssl','nsenter','curl','ss','systemctl','python3'):
  assert shutil.which(n,path=ENV['PATH']),n
 required=settings(*args.settings)
 if required:
  data=binaries['candidate'].read_bytes()
  assert all(q.split('=')[0].encode() in data for q in required),'Selected binary does not implement these options'
  del data
 return binaries,sums
def clean(folder,names,identity,scratch):
 assert folder.resolve()==folder and folder.parent==scratch and scratch.is_relative_to(Path('/opt'))
 assert re.fullmatch('se-replay-[0-9a-f]{16}',folder.name)and folder.lstat().st_ino==identity
 files=list(folder.iterdir())
 for path in files:
  st=path.lstat()
  assert path.name in names and path.resolve()==path and st.st_uid==0 and st.st_nlink==1 and stat.S_ISREG(st.st_mode)
 for path in files:path.unlink()
 folder.rmdir()
def invoke(args,ref,cases,files):
 import fcntl
 binaries,sums=preflight(args,ref)
 names={'S.json','T.json','C.json','U.json','private.json','local.json','client.json','serverT.json','server.json','serverU.json','nginx.conf','ec.pem','eckey.pem'}
 drivers={n:HERE/n for n in files if (n.endswith('.py')and n not in ('run.py','assess.py')) or n=='plans.json'}
 names.update(drivers)
 names.update(binaries)
 scratch=args.scratch
 assert scratch.resolve()==scratch and scratch.is_relative_to(Path('/opt')) and scratch.is_dir()
 for p in (scratch,*scratch.parents):
  assert p.stat().st_uid==0 and not p.stat().st_mode&0o022
 assert shutil.disk_usage(scratch).free>700*1024**2
 folder=scratch/('se-replay-'+secrets.token_hex(8))
 assert not folder.exists()and not folder.is_symlink()
 # Prevent a second simultaneous load from the same benchmark kit.
 with (HERE/'run.py').open('rb') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
  os.umask(0o022)
  folder.mkdir(mode=0o711)
  identity=folder.stat().st_ino
  try:
   host=[readings()]
   for k,f in {**drivers,**binaries}.items():
    target=folder/k
    # Keep executable installation identical across all user-supplied binaries.
    # The file page cache layout can appreciably change mapped file PSS.
    with f.open('rb',buffering=0) as src,target.open('xb',buffering=0) as dst:
     shutil.copyfileobj(src,dst,4096)
    target.chmod(0o755 if k in binaries else 0o644)
    assert sha(target)==(sums[k]if k in binaries else files[k])
   util('openssl','req','-x509','-nodes','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1','-days','1','-subj','/CN=localhost','-addext','subjectAltName=DNS:localhost,DNS:site.test,DNS:vision.test,DNS:trojan.test','-keyout',folder/'eckey.pem','-out',folder/'ec.pem')
   (folder/'eckey.pem').chmod(0o644)
   samples=[]
   for case in cases:
    assert not util('systemctl','list-units','seloop'+folder.name[-12:]+'*','--no-legend','--no-pager')
    proc=subprocess.run(['/usr/bin/python3','-I',folder/'suite.py',folder,*case],env=ENV|{'SE_BENCH_SWITCHES':json.dumps(args.settings),'SE_LOCAL_TRIAL':folder.name,'SE_BENCH_TUN':'3' if args.tun_stream else '0'},cwd=folder,capture_output=True,text=True)
    if proc.returncode:
     place=[s.strip().split(', line ')[-1]for s in proc.stderr.splitlines() if 'suite.py", line 'in s]
     raise RuntimeError('Test failed in suite.py at '+str(place[-3:]))
    lanes=[json.loads(line)for line in proc.stdout.splitlines()if line.startswith('{"kind":')]
    assert len(lanes)==2 and sorted(x['kind']for x in lanes)==sorted(case[-2:])
    assert not util('docker','ps','-aq','--filter','name=seloop'+folder.name[-12:])
    host.append(readings())
    assert host[-1]['errors']==host[0]['errors'],'Host pressure changed, discard the pair'
    assert all(v['tun_started']==(args.tun_stream and v['kind']=='S')for v in lanes)
    samples.append(lanes)
   return dict(settings=args.settings,profile=args.profile,tun_stream=args.tun_stream,copy_block=4096,binaries=sums,stock_matches=sums.get('stock')==IMAGE if ref=='C'else None,cases=cases,host=host,samples=samples)
  finally:
   clean(folder,names,identity,scratch)
if __name__=='__main__':
 options,ref,cases,files=plan()
 if not options.run:
  print(json.dumps(dict(settings=options.settings,profile=options.profile,tun_stream=options.tun_stream,reference=options.reference,commands=cases,verified_files=len(files)),indent=2))
 else:
  report=invoke(options,ref,cases,files)
  validate_settings(report)
  print(json.dumps(report,indent=2,allow_nan=False))
