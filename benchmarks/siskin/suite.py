#!/usr/bin/env python3
"""Compare isolated TLS/L4 proxy and stock Xray on one vCPU per server."""
import concurrent.futures, json, os, re, subprocess as sp, sys, time, threading, uuid
from pathlib import Path
from contextlib import ExitStack
from statistics import median
import hashlib

def cmd(*a,timeout=12,check=True):
 r=sp.run(a,stdout=sp.PIPE,stderr=sp.PIPE,text=True,timeout=timeout)
 if check and r.returncode:
  raise RuntimeError(f'{a[0]} {r.returncode} {r.stderr[-1000:]} {r.stdout[-300:]}')
 return r.stdout.strip()
base=Path(sys.argv[1])
mode,rate,seconds,size,left,right=sys.argv[2:]
rate,seconds,size=map(int,(rate,seconds,size))
transport={'xhttp':0,'grpc':1,'vision':2,'trojan':3}
assert mode in ['stream-one','packet-up',*transport]
assert {left,right} in ({'S','C'},{'S','N'})
tun_opt=os.environ.get('SE_BENCH_TUN')=='3'
tunenv=['CADDY_SE_EXPERIMENT_XRAY_TUN=3','CADDY_SE_EXPERIMENT_XRAY_SERVICE=grpc']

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

config=json.loads(os.environ['SE_BENCH_SWITCHES'])
wanted=settings(*config)
policy=config[1]
driver = 'wave.py'
if mode in transport:
 driver='hold.py' if mode=='vision' and rate==80 else mode+'.py'
elif seconds in (32,48):driver='mix384.py'
assert 1<=seconds<=48 and 1<=rate<=128 and size in (16384,131072)
assert __debug__ and sys.flags.isolated and os.geteuid()==0
assert re.fullmatch('se-replay-[0-9a-f]{16}',base.name) and base.resolve()==base and base.is_relative_to(Path('/opt'))
assert base.stat().st_uid==0 and base.stat().st_mode&0o777==0o711
assert os.environ.get('SE_LOCAL_TRIAL')==base.name and (base/'suite.py').resolve()==Path(__file__).resolve()
assert sys.argv[2:] in [entry['argv']+order for entry in json.loads((base/'plans.json').read_text()).values() for order in entry['order']]
image='nginx@sha256:5cb45c65713151f856f6b64f6a9b6a96b74d6a10709a7aa18919a444fd00bffa'
barrier=threading.Barrier(2,timeout=14)
def proc(u):
 return int(cmd('systemctl','show',u,'-P','MainPID'))
def group(pid):
 return Path('/sys/fs/cgroup'+Path(f'/proc/{pid}/cgroup').read_text().strip().split('::')[1])
def stat(d):
 return {k:int(v) for k,v in (l.split() for l in (d/'cpu.stat').read_text().splitlines())}
def queues(ns):
 return {s.split()[0]:int(s.split()[1]) for s in ns('nstat','-az','TcpExtListenOverflows','TcpExtListenDrops','TcpExtTCPReqQFullDrop').splitlines() if s.startswith('Tcp')}
def fd(p):return len(os.listdir(f'/proc/{p}/fd'))
def write(file,data):
 p=base/file
 p.write_text(json.dumps(data) if isinstance(data,dict) else data)
 return p
def configs():
 user=str(uuid.uuid4())
 trojan=str(uuid.uuid4())
 pair=cmd(base/'xray','x25519')
 private=re.search(r'PrivateKey:\s*(\S+)',pair)[1]
 public=re.search(r'Password \(PublicKey\):\s*(\S+)',pair)[1]
 sid=os.urandom(8).hex()
 cert=str(base/'ec.pem')
 key=str(base/'eckey.pem')
 log={'loglevel':'error','access':'none'}
 server=dict(log=log,inbounds=[],outbounds=[{'protocol':'freedom','settings':{'finalRules':[{'action':'allow','network':'tcp','ip':['127.0.0.1/32'],'port':'7675'}]}}])
 client=dict(log=log,inbounds=[],outbounds=[],routing=dict(rules=[]))
 for i,proto in enumerate(['xhttp','grpc','vision','trojan']):
  protocol='trojan' if i==3 else 'vless'
  usercfg={'id':user}
  if i==2:usercfg['flow']='xtls-rprx-vision'
  incoming={'clients':[usercfg],'decryption':'none'}
  outgoing={'vnext':[{'address':'127.0.0.1','port':7673,'users':[dict(usercfg,encryption='none')]}]}
  if i==3:
   incoming={'clients':[{'password':trojan}]}
   outgoing={'servers':[dict(address='127.0.0.1',port=7673,password=trojan)]}
  if i<2:
   sv={'network':'xhttp','security':'none','xhttpSettings':{'path':'/transport.js','mode':('stream-one' if mode in transport else mode)}} if i==0 else {'network':'grpc','security':'none','grpcSettings':{'serviceName':'grpc'}}
   cl=dict(sv,security='tls',tlsSettings={'serverName':'localhost','alpn':['h2']})
  elif i==2:
   sv=dict(network='tcp',security='reality',realitySettings=dict(dest='127.0.0.1:7679',serverNames=['vision.test'],privateKey=private,shortIds=[sid]))
   cl=dict(network='tcp',security='reality',realitySettings=dict(serverName='vision.test',fingerprint='chrome',password=public,shortId=sid))
  else:
   sv=dict(network='tcp',security='tls',tlsSettings=dict(certificates=[dict(certificateFile=cert,keyFile=key)],alpn=['http/1.1']))
   cl=dict(network='tcp',security='tls',tlsSettings=dict(serverName='trojan.test',alpn=['http/1.1']))
  if i<2:sv['sockopt']={'trustedXForwardedFor':['X-Forwarded-For']}
  if i>=2:sv['sockopt']={'acceptProxyProtocol':True}
  server['inbounds'].append(dict(tag=proto,listen='127.0.0.1',port=[7676,7677,7678,7674][i],protocol=protocol,settings=incoming,streamSettings=sv))
  client['inbounds'].append(dict(tag=proto,listen='127.0.0.1',port=7680+i,protocol='socks',settings=dict(auth='noauth',udp=False)))
  client['outbounds'].append(dict(tag=proto,sendThrough='127.0.0.'+str(i+2),protocol=protocol,settings=outgoing,streamSettings=cl))
  client['routing']['rules'].append(dict(type='field',inboundTag=[proto],outboundTag=proto))
 server['outbounds'][0]['tag']='echo'
 server['log']=dict(loglevel='error',access='/tmp/bench-access.log')
 write('serverT.json',server)
 for j,path in [(2,'/tmp/l4/vision.sock'),(3,'/tmp/l4/trojan.sock')]:
  entry=server['inbounds'][j]
  entry['listen']=path
  entry.pop('port')
  assert entry['streamSettings']['sockopt']['acceptProxyProtocol']
 write('server.json',server)
 server['inbounds'][2]['streamSettings']['realitySettings']['dest']='/tmp/site/test.sock'
 write('serverU.json',server)
 write('client.json',client)
 tls={'certificates':{'load_files':[{'certificate':cert,'key':key}]}}
 def passthrough(name,port):
  return {'match':[{'tls':{'sni':[name]}}],'handle':[{'handler':'proxy','upstreams':[{'dial':['127.0.0.1:'+str(port)]}]}]}
 def web(port,routes):
  return dict(listen=['127.0.0.1:'+str(port)],protocols=['h1','h2'],tls_connection_policies=[dict(alpn=['h2','http/1.1'])],automatic_https={'disable':True},routes=routes)
 for kind in ['S','C']:
  routes=[passthrough(name,port) for name,port in [('vision.test',7678),('trojan.test',7674),('site.test',7679)]]
  for route in routes[:2]:route['handle'][0]['proxy_protocol']='v2'
  servers={'site':web(7679,[{'handle':[dict(handler='static_response',body='unified',status_code=200)]}])}
  apps={'tls':tls,'layer4':{'servers':{'front':dict(listen=['127.0.0.1:7673'],routes=routes)}},'http':dict(servers=servers)}
  if kind=='S':
   h=dict(handler='se_tls',certificate=cert,key=key,grpc='127.0.0.1:7677',xhttp='127.0.0.1:7676',fallback='127.0.0.1:7669',grpc_prefix='/grpc/',xhttp_path='/transport.js')
   routes.append({'match':[{'tls':{'sni':['localhost']}}],'handle':[h]})
  else:
   routes.append(passthrough('localhost',7671))
   paths=[]
   for match,port in [(['/grpc/*'],7677),(['/transport.js','/transport.js/*'],7676)]:
    handler={'handler':'reverse_proxy','transport':{'protocol':'http','versions':['h2c','2']},'upstreams':[{'dial':'127.0.0.1:'+str(port)}],'flush_interval':-1}
    paths.append({'match':[{'path':match}],'handle':[handler]})
   routes[-1]['handle'][0]['proxy_protocol']='v2'
   servers['svc']=web(7671,paths)
   servers['svc']['listener_wrappers']=[{'wrapper':'proxy_protocol','allow':['127.0.0.1/32']},{'wrapper':'tls'}]
  if kind=='S':write('T.json',{'admin':{'disabled':True},'apps':apps})
  for j,path in [(0,'/tmp/l4/vision.sock'),(1,'/tmp/l4/trojan.sock')]:
   handler=routes[j]['handle'][0]
   assert handler['proxy_protocol']=='v2'
   handler['upstreams'][0]['dial']=['unix/'+path]
  write(kind+'.json',{'admin':{'disabled':True},'apps':apps})
  if kind in ('S','C'):
   servers['site']['listen'].append('unix//tmp/site/test.sock|0666')
   write('U.json' if kind=='S' else 'C.json',{'admin':{'disabled':True},'apps':apps})
   if kind=='S':
    import copy
    reduced=copy.deepcopy(apps)
    web_servers=reduced['http']['servers']
    web_servers['local']=copy.deepcopy(web_servers['site'])
    web_servers['local']['listen']=[web_servers['site']['listen'].pop()]
    web_servers['local']['tls_connection_policies'][0]['disable_session_tickets']=True
    write('local.json',{'admin':{'disabled':True},'apps':reduced})
    del web_servers['local']['tls_connection_policies']
    web_servers['local']['se_local_tls']=dict(certificate=cert,key=key)
    write('private.json',{'admin':{'disabled':True},'apps':reduced})
 write('nginx.conf','''daemon off;
worker_processes 1;
worker_rlimit_nofile 4096;
pid /tmp/nginx.pid;
error_log stderr warn;
events {worker_connections 1024;}
stream {
 map $ssl_preread_server_name $backend {
  vision.test unix:/run/l4/vision.sock;
  trojan.test unix:/run/l4/trojan.sock;
  site.test 127.0.0.1:7672;
  localhost 127.0.0.1:7671;
  default 127.0.0.1:7669;
 }
 server {
  listen 127.0.0.1:7673;
  ssl_preread on;
  proxy_protocol on;
  proxy_pass $backend;
 }
}
http {
 client_max_body_size 4m;
 server {
  listen 127.0.0.1:7679 ssl;
  listen unix:/run/site/test.sock ssl;
  listen 127.0.0.1:7672 ssl proxy_protocol;
  ssl_certificate /bench/ec.pem;
  ssl_certificate_key /bench/eckey.pem;
  ssl_protocols TLSv1.2 TLSv1.3;
  ssl_prefer_server_ciphers on;
  ssl_conf_command Ciphersuites TLS_CHACHA20_POLY1305_SHA256:TLS_AES_256_GCM_SHA384:TLS_AES_128_GCM_SHA256;
  http2 on;
  location / { return 200 unified; }
 }
 access_log off;
 client_body_temp_path /tmp/client;
 proxy_temp_path /tmp/proxy;
 fastcgi_temp_path /tmp/fastcgi;
 uwsgi_temp_path /tmp/uwsgi;
 scgi_temp_path /tmp/scgi;
 upstream grpcfixture { server 127.0.0.1:7677; keepalive 8; }
 upstream fixture { server 127.0.0.1:7676; keepalive 8; }
 server {
  listen 127.0.0.1:7671 ssl proxy_protocol;
  ssl_certificate /bench/ec.pem;
  ssl_certificate_key /bench/eckey.pem;
  ssl_protocols TLSv1.2 TLSv1.3;
  ssl_prefer_server_ciphers on;
  ssl_conf_command Ciphersuites TLS_CHACHA20_POLY1305_SHA256:TLS_AES_256_GCM_SHA384:TLS_AES_128_GCM_SHA256;
  http2 on;
  keepalive_requests 4096;
  location ~ ^/(transport[.]js(/|$)) {
   proxy_http_version 2;
   proxy_set_header Connection "";
   proxy_set_header Host $http_host;
   proxy_set_header X-Forwarded-For $proxy_protocol_addr;
   proxy_set_header X-Forwarded-Proto $scheme;
   proxy_set_header X-Forwarded-Host $http_host;
   proxy_buffering off;
   proxy_request_buffering off;
   proxy_pass http://fixture;
  }
  location /grpc/ {
   proxy_http_version 2;
   proxy_set_header Connection "";
   proxy_set_header Host $http_host;
   proxy_set_header X-Forwarded-For $proxy_protocol_addr;
   proxy_set_header X-Forwarded-Proto $scheme;
   proxy_set_header X-Forwarded-Host $http_host;
   proxy_buffering off;
   proxy_request_buffering off;
   proxy_pass http://grpcfixture;
  }
 }
}
''')
def lane(i,kind):
 original=kind
 uds_site=True
 direct_tcp=False
 use_ec=True
 xgc='60'
 if kind=='T':kind='S'
 burst=1 if rate==40 else 10
 cpu,clientcpu,echocpu,drivercpu=5+i,1+i,3+i,7+i
 prefix='seloop'+base.name[-12:]+str(i)
 slice_name=prefix+'.slice'
 anchor=prefix+'-anchor'
 nginx=prefix+'-nginx'
 units=[]
 def journal():return
 def docker(name,*args):
  return cmd('docker','run','--name',name,'--label','org.caddy-se.benchmark=true','--rm','-d','--pull','never','--cpuset-cpus',str(cpu),'--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--user','101:101',*args)
 def ns(*a):return cmd('nsenter','-t',str(apid),'-n','--',*a)
 def ready(port):
  for _ in range(50):
   if ns('ss','-Hlnt',f'( sport = :{port} )'):return
   time.sleep(.08)
  raise RuntimeError(f'listener {port} unavailable')
 def start(n,c,ram,*args,measured=False,wait=False):
  u=prefix+'-'+n
  units.append(u)
  props=[f'NetworkNamespacePath=/proc/{apid}/ns/net',f'AllowedCPUs={c}','DynamicUser=yes','ProtectSystem=strict','ProtectHome=yes','NoNewPrivileges=yes','PrivateTmp=yes','LimitNOFILE=4096','TasksMax=64','RuntimeMaxSec=95','MemorySwapMax=0',f'MemoryMax={ram}M','CPUWeight=100']
  opts=['--quiet','--collect','--unit='+u,'-E','GOMAXPROCS=1','-E','HOME=/tmp']
  if n in ('front','server'):
   props.append(('BindPaths=' if n=='server' else 'BindReadOnlyPaths=')+str(sockets)+':/tmp/l4')
   if uds_site:props.append(('BindPaths=' if n=='front' else 'BindReadOnlyPaths=')+str(sitepath)+':/tmp/site')
  if n=='tlscheck':props.append('BindReadOnlyPaths='+str(sitepath)+':/tmp/site')
  if n in ('warm','load'):opts+=['-E','BURST='+('1' if n=='warm' else str(burst))]
  if n=='server' and True:props.append('TimerSlackNSec=500000')
  if n=='front' and original=='S' and (policy=='process'or policy.startswith('front')):props.append('CPUSchedulingPolicy=batch')
  if n=='server' and xgc:opts+=['-E','GOGC='+xgc]
  if n=='front' and kind=='S':opts+=['-E','GOGC='+'32']
  if n=='front' and kind=='S' and tun_opt:opts+=[v for arg in tunenv for v in ('-E',arg)]
  if n=='front' and kind=='S':opts+=[v for arg in wanted for v in ('-E',arg)]

  if n=='front' and kind=='S':opts+=['-E','GODEBUG=memprofilerate=0']
  if measured:opts+=['--slice='+slice_name]
  if wait:opts+=['--wait','--pipe']
  else:opts+=['--service-type=exec']
  for p in props:opts+=['-p',p]
  out=cmd('systemd-run',*opts,*args,timeout=72 if wait else 10)
  return out if wait else proc(u)
 def probe(n,r,d):
  return json.loads(start(n,drivercpu,128,'/usr/bin/python3',base/(driver if n=='load' else 'wave.py'),'--rate',str(r),'--seconds',str(d),'--size',str(size),wait=True))
 assert not cmd('docker','ps','-aq','--filter','name='+prefix)
 assert not Path('/sys/fs/cgroup',slice_name).exists()
 import tempfile
 root=Path(tempfile.mkdtemp(prefix='se-temporary-sockets-',dir='/run'))
 assert root.resolve()==root and root.stat().st_uid==0 and root.stat().st_mode&0o777==0o700
 sockets=root/'uds'
 sockets.mkdir()
 sockets.chmod(0o733)
 sitepath=root/'site'
 sitepath.mkdir()
 sitepath.chmod(0o733)
 try:
  docker(anchor,'--network','none','--memory=16m','--memory-swap=16m','--pids-limit=8','--entrypoint','/bin/sleep',image,'120')
  apid=int(cmd('docker','inspect','-f','{{.State.Pid}}',anchor))
  net=os.readlink(f'/proc/{apid}/ns/net')
  assert net!=os.readlink('/proc/self/ns/net') and not ns('ip','route') and not ns('ss','-Hlnt')
  before=queues(ns)
  echo=start('echo',echocpu,128,'/usr/bin/python3',base/'keep.py')
  ready(7675)
  server=start('server',cpu,256,base/'xray','run','-c',base/('serverU.json' if uds_site else 'server.json'),measured=True)
  for port in [7676,7677]:ready(port)
  slack_set={int((Path('/proc')/t.name/'timerslack_ns').read_text()) for t in Path(f'/proc/{server}/task').iterdir()}
  print('server slack ns',original,sorted(slack_set),flush=True)
  if True:assert slack_set=={500000},slack_set
  else:assert slack_set=={50000},slack_set
  assert [b for b in Path(f'/proc/{server}/environ').read_bytes().split(b'\0') if b.startswith(b'GOGC=')]==([('GOGC='+xgc).encode()] if xgc else [])
  if direct_tcp:
   for port in (7678,7674):ready(port)
   assert not any(sockets.iterdir())
  else:
   for sock in ['vision.sock','trojan.sock']:
    p=sockets/sock
    for _ in range(50):
     if p.is_socket():break
     time.sleep(.04)
    assert p.is_socket() and not p.is_symlink() and p.stat().st_uid==Path(f'/proc/{server}').stat().st_uid,p
    p.chmod(0o666)
   assert not ns('ss','-Hlnt','( sport = :7678 or sport = :7674 )')
   xs=ns('ss','-Hlx')
   assert all(t in xs for t in ('/tmp/l4/vision.sock','/tmp/l4/trojan.sock')),xs[:400]
   print('uds queues',kind,[l for l in xs.splitlines() if '/tmp/l4/' in l])
  if kind=='N':
   docker(nginx,'--network=container:'+anchor,'--mount',f'type=bind,src={sockets},dst=/run/l4,readonly','--mount',f'type=bind,src={sitepath},dst=/run/site','--tmpfs','/tmp:rw,noexec,nosuid,size=16m','--cgroup-parent='+slice_name,'--ulimit','nofile=4096:4096','--memory=192m','--memory-swap=192m','--pids-limit=48','--mount',f'type=bind,src={base},dst=/bench,readonly','--entrypoint','/usr/sbin/nginx',image,'-c','/bench/nginx.conf')
   front=int(cmd('docker','inspect','-f','{{.State.Pid}}',nginx))
  else:
   front=start('front',cpu,192,base/'candidate' if kind=='S' else base/'stock','run','--config',base/('private.json' if original=='S' else 'U.json' if kind=='S' else kind+'.json'),measured=True)
  ready(7673)
  site_probe=[]
  if uds_site:
   sock=sitepath/'test.sock'
   for _ in range(50):
    if sock.is_socket():break
    time.sleep(.04)
   assert sock.is_socket() and not sock.is_symlink() and sock.stat().st_uid==Path(f'/proc/{front}').stat().st_uid
   print('TLS UDS',original,[a for a in ns('ss','-Hlx').splitlines() if '/site/' in a])
   site_probe=start('tlscheck',drivercpu,96,base/'check',base/'ec.pem',wait=True).splitlines()
   assert len(site_probe)==2 and all('TLS 1.3' in line for line in site_probe),site_probe
   print('probe group',original,site_probe)
   if kind=='S':
    details=start('tlscheck',drivercpu,96,base/'probe',base/'ec.pem','local' if original=='S' else 'default',wait=True)
    print('resumption',original,details.splitlines(),flush=True)
   for v in ['--http1.1','--http2']:
    assert ns('curl','-fsS','--noproxy','*','--max-time','2','--unix-socket',sock,'--cacert',base/'ec.pem',v,'https://vision.test/')=='unified'
   if original=='S':
    for v in ['--http1.1','--http2']:
     body=ns('curl','-fsS','--noproxy','*','--max-time','3','--unix-socket',sock,'--cacert',base/'ec.pem',v,'https://vision.test/','-w',' %{http_version}')
     assert body==('unified 2' if v=='--http2' else 'unified 1.1'),body
    for vr in ['-tls1_2','-tls1_3']:
     peer=sp.run(['nsenter','-t',str(apid),'-n','--','openssl','s_client','-unix',str(sock),'-servername','vision.test','-verify_hostname','vision.test','-verify_return_error','-CAfile',str(base/'ec.pem'),vr,'-alpn','h2'],input=b'',capture_output=True,timeout=4)
     assert peer.returncode==0 and b'Verify return code: 0' in peer.stdout and b'ALPN protocol: h2' in peer.stdout and (base/'ec.pem').read_bytes().strip() in peer.stdout,peer.stderr[:180]
    print('local TLS verified',original,flush=True)
  if kind!='S':ready(7671)
  elif ns('ss','-Hlnt','( sport = :7671 )'):raise RuntimeError('unexpected internal relay')
  client=start('client',clientcpu,256,'-E','SSL_CERT_FILE='+str(base/'ec.pem'),base/'xray','run','-c',base/'client.json')
  for port in range(7680,7684):ready(port)
  for proto,version in [('--http1.1','1.1'),('--http2','2')]:
   body=ns('curl','-fsS','--noproxy','*','--max-time','3','--cacert',str(base/('ec.pem' if use_ec else 'ec.pem')),'--resolve','site.test:7673:127.0.0.1',proto,'https://site.test:7673/','-w',' %{http_version}')
   assert body=='unified '+version,body
  certfile=base/('ec.pem' if use_ec else 'ec.pem')
  hs=sp.run(['nsenter','-t',str(apid),'-n','--','openssl','s_client','-connect','127.0.0.1:7679','-servername','vision.test','-verify_hostname','vision.test','-verify_return_error','-CAfile',certfile,'-tls1_3','-alpn','h2'],input=b'',capture_output=True,timeout=4)
  assert hs.returncode==0 and b'ALPN protocol: h2' in hs.stdout and b'Verify return code: 0' in hs.stdout
  assert certfile.read_bytes().strip() in hs.stdout
  selection={}
  for label,suites in [('aes_first','TLS_AES_128_GCM_SHA256:TLS_AES_256_GCM_SHA384:TLS_CHACHA20_POLY1305_SHA256'),('chacha_first','TLS_CHACHA20_POLY1305_SHA256:TLS_AES_128_GCM_SHA256:TLS_AES_256_GCM_SHA384'),('aes_only','TLS_AES_128_GCM_SHA256')]:
   hs=sp.run(['nsenter','-t',str(apid),'-n','--','openssl','s_client','-connect','127.0.0.1:7679','-servername','vision.test','-verify_hostname','vision.test','-verify_return_error','-CAfile',certfile,'-tls1_3','-alpn','h2','-ciphersuites',suites],input=b'',capture_output=True,timeout=4)
   assert hs.returncode==0 and b'ALPN protocol: h2' in hs.stdout and b'Verify return code: 0' in hs.stdout
   selection[label]=re.search(rb'Cipher is ([A-Za-z0-9_-]+)',hs.stdout)[1].decode()
  assert selection['aes_only']=='TLS_AES_128_GCM_SHA256'
  print('site preference',original,selection,flush=True)
  print('site verified',original,certfile.name)
  assert selection['aes_first']==selection['chacha_first']=='TLS_CHACHA20_POLY1305_SHA256'
  fgc='32' if kind=='S' else None
  if kind=='S':
   settings=Path(f'/proc/{front}/environ').read_bytes().split(bytes([0]))
   assert sorted(v.decode() for v in settings if v.startswith(b'CADDY_SE_EXPERIMENT_XRAY_'))==sorted(tunenv if tun_opt else [])
   assert all(v.encode()in settings for v in wanted)
  if fgc: assert [b for b in Path(f'/proc/{front}/environ').read_bytes().split(b'\0') if b.startswith(b'GOGC=')]==[b'GOGC=32']
  if kind=='S':assert b'GODEBUG=memprofilerate=0' in Path(f'/proc/{front}/environ').read_bytes().split(b'\0')
  stack=group(server).parent
  assert stack==group(front).parent==Path('/sys/fs/cgroup',slice_name)
  groups={'node':stack,'proxy':group(front),'xray':group(server),'client':group(client),'echo':group(echo)}
  sched_policy=[]
  assert group(front)==groups['proxy'] and os.readlink(f'/proc/{front}/ns/net')==net
  for tid in Path(f'/proc/{front}/task').iterdir():
   try:vals=[os.sched_getscheduler(int(tid.name)),os.getpriority(os.PRIO_PROCESS,int(tid.name))]
   except ProcessLookupError:continue
   sched_policy.append(vals)
  taskclass=set(map(tuple,sched_policy))
  assert taskclass
  weight=int((groups['proxy']/'cpu.weight').read_text())
  desired=(os.SCHED_BATCH,0) if original=='S' and (policy=='process'or policy.startswith('front')) else (os.SCHED_OTHER,0)
  assert desired in taskclass and taskclass.issubset({(0,0),(3,0)} if original=='S' and policy not in ('ordinary','process')else {desired}),taskclass
  assert weight==(100 if original=='S' else 100),weight
  assert os.sched_getaffinity(front)==os.sched_getaffinity(server)=={cpu}
  print('front class',original,desired,weight,flush=True)
  front_sched=[*desired,weight]
  def thread_classes():
   assert os.readlink(f'/proc/{front}/ns/net')==net and group(front)==groups['proxy']
   sets=[[],[]]
   for tid in Path(f'/proc/{front}/task').iterdir():
    try:
     pol=os.sched_getscheduler(int(tid.name));nice=os.getpriority(os.PRIO_PROCESS,int(tid.name));name=(tid/'comm').read_text().strip()
    except (FileNotFoundError,ProcessLookupError):continue
    assert pol in (os.SCHED_OTHER,os.SCHED_BATCH) and nice==0
    sets[int(name=='se-xhttp')].append(pol)
   other,engine=sets
   assert other
   if original!='S'or policy in ('ordinary','process','h2'):assert set(other)=={desired[0]}
   assert os.sched_getscheduler(server)==os.SCHED_OTHER
   if original=='S' and (policy.startswith('h2')or policy.startswith('front')):assert engine==[os.SCHED_BATCH]
   else:assert set(engine)<={desired[0]}and (original=='S'or not engine)
   return [len(other),other.count(os.SCHED_BATCH),len(engine),engine.count(os.SCHED_BATCH)]
  event_samples=[thread_classes()]
  pids=[int(p) for p in (group(front)/'cgroup.procs').read_text().split()]
  assert len(pids)==(2 if kind=='N' else 1)
  for pid,c in [(server,cpu),(client,clientcpu),(echo,echocpu)]+[(p,cpu) for p in pids]:
   assert os.readlink(f'/proc/{pid}/ns/net')==net and os.sched_getaffinity(pid)=={c}
   assert re.search(r'Max open files\s+4096\s+4096',Path(f'/proc/{pid}/limits').read_text())
  if kind=='S':
   assert any(t.read_text().strip()=='se-xhttp' for t in Path(f'/proc/{front}/task').glob('*/comm'))
  test=sp.run(['nsenter','-t',str(apid),'-n','--','openssl','s_client','-connect','127.0.0.1:7673','-servername','localhost','-verify_hostname','localhost','-verify_return_error','-CAfile',base/'ec.pem','-alpn','h2'],input=b'',capture_output=True,timeout=4)
  assert test.returncode==0 and b'ALPN protocol: h2' in test.stdout and b'Verify return code: 0' in test.stdout
  negotiated=re.search(rb'Cipher is ([A-Za-z0-9_-]+)',test.stdout)
  print('openssl default',kind,negotiated.group(1).decode() if negotiated else 'unknown')
  if kind in ('S','N'):
   assert negotiated and negotiated.group(1)==b'TLS_CHACHA20_POLY1305_SHA256'
   for suite in ['TLS_AES_128_GCM_SHA256','TLS_AES_256_GCM_SHA384']:
    single=sp.run(['nsenter','-t',str(apid),'-n','--','openssl','s_client','-connect','127.0.0.1:7673','-servername','localhost','-verify_hostname','localhost','-verify_return_error','-CAfile',base/'ec.pem','-alpn','h2','-tls1_3','-ciphersuites',suite],input=b'',capture_output=True,timeout=4)
    assert single.returncode==0 and ('Cipher is '+suite).encode() in single.stdout and b'ALPN protocol: h2' in single.stdout
  def anon_kib(procs=pids):
   from collections import Counter
   sections=Counter()
   for pid in procs:
    region='other'
    for line in Path(f'/proc/{pid}/smaps').read_text().splitlines():
     if re.match(r'^[0-9a-f]+-[0-9a-f]+ ',line):
      parts=line.split(maxsplit=5)
      desc=parts[5] if len(parts)>5 else ''
      region='unlabelled'
      if desc.startswith('[anon: Go:') or desc.startswith('[anon:Go:'):
       region=desc[6:-1].strip()
      elif desc in ('[stack]','[heap]'):region=desc
      elif desc.startswith('/'):region='file-private'
      elif desc:region='other'
     elif line.startswith('Anonymous:'):
      kb=int(line.split()[1])
      if kb:sections[region]+=kb
   return dict(sections)
  def idle_view():
   query={}
   for k,pp in (('proxy',pids),('xray',[server])):
    gv=groups[k]
    state={'current':int((gv/'memory.current').read_text()),'stat':{l.split()[0]:int(l.split()[1])for l in (gv/'memory.stat').read_text().splitlines() if l.split()[0] in ('anon','kernel','sock','pagetables','file','slab')}}
    for pid in pp:
     assert os.readlink(f'/proc/{pid}/ns/net')==net and group(pid)==gv
     for line in Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines():
      fname,_,rest=line.partition(':')
      if fname in ('Pss','Pss_File','Pss_Anon','Swap','Private_Dirty','Rss'):
       state[fname]=state.get(fname,0)+int(rest.split()[0])*1024
    query[k]=state
   query['node']=int((stack/'memory.current').read_text())
   return query
  steady=[idle_view()]
  def fixed_work(unit):
   code="import json,os,sys,time,zlib\ncpu=int(sys.argv[1])\nassert os.sched_getaffinity(0)=={cpu}\nblock=bytes(range(256))*1024\ndef trial():\n w=time.monotonic_ns()\n c=time.process_time_ns()\n v=sum(j*j for j in range(145000))\n for _ in range(30):\n  v+=len(zlib.compress(block,1))\n d=time.process_time_ns()-c\n return v,round(d/1e6,3),round((time.monotonic_ns()-w)/1e6,3)\nz=trial()[0]\nr=[trial() for _ in range(5)]\nassert all(k[0]==z and 0<k[1]<2500 for k in r)\nprint(json.dumps([cpu,z,[k[1] for k in r],[k[2] for k in r]]))"
   values=json.loads(start(unit,cpu,48,'/usr/bin/python3','-c',code,str(cpu),wait=True))
   assert values[0]==cpu and len(values)==4 and len(values[2])==len(values[3])==5
   print("calibration",unit,cpu,sorted(values[2])[2],sorted(values[3])[2],flush=True)
   return values
  cal_before=fixed_work("cpubefore")
  pages=[anon_kib()]
  xpages=[anon_kib([server])]
  with concurrent.futures.ThreadPoolExecutor(1) as warm:
   job=warm.submit(probe,'warm',24,2)
   expected={7673,7676,7677} | ({7671} if kind!='S' else set())
   ports=set()
   while not job.done():
    details=ns('ss','-Hnta')
    for line in details.splitlines():
     if line.startswith("LISTEN"):continue
     ports.update(p for p in (7673,7671,7676,7677) if ':'+str(p) in line)
    if ports==expected:break
    time.sleep(.025)
   assert job.result()['requests']==48
   assert ports==expected,ports
  def scheduler():
   tot=[0]*3
   for t in (task for process in pids for task in Path(f'/proc/{process}/task').iterdir()):
    try: d=list(map(int,(t/'schedstat').read_text().split()[:3]))
    except (FileNotFoundError,ProcessLookupError):continue
    for j,val in enumerate(d):tot[j]+=val
   return tot
  time.sleep(1.0)

  pages.append(anon_kib())
  xpages.append(anon_kib([server]))
  steady.append(idle_view())
  def sched_tasks(ids):
   out={}
   for p in ids:
    assert group(p) in (groups['xray'],groups['proxy']) and os.readlink(f'/proc/{p}/ns/net')==net
    for t in Path(f'/proc/{p}/task').iterdir():
     try:
      detail=dict(line.split(':',1) for line in (t/'status').read_text().splitlines() if ':' in line)
      name=detail['Name'].strip()
      w=(t/'wchan').read_text().strip()
      cpu,delay,n=map(int,(t/'schedstat').read_text().split()[:3])
      u,k=map(int,(t/'stat').read_text().rsplit(')',1)[1].split()[11:13])
      sw,pre=[int(detail[name]) for name in ('voluntary_ctxt_switches','nonvoluntary_ctxt_switches')]
      io=dict(l.split(':') for l in (t/'io').read_text().splitlines())
      rd,wr=map(int,(io['syscr'],io['syscw']))
      out[t.name]=[name,w,cpu,delay,n,sw,pre,u,k,rd,wr]
     except (FileNotFoundError,ProcessLookupError):continue
   return out
  def task_results(left,right):
   rows=[]
   for tid,z in right.items():
    orig=left.get(tid,['','']+[0]*9)
    rows.append([z[0],orig[1],z[1]]+[b-a for a,b in zip(orig[2:],z[2:])])
   return sorted(rows,key=lambda a:-a[3])
  front_threads=sched_tasks(pids)
  xray_threads=sched_tasks([server])
  begin_sched=scheduler()
  barrier.wait()
  def counts():
   a=[dict(line.split(': ') for line in Path(f'/proc/{pid}/io').read_text().splitlines()) for pid in pids]
   return {k:sum(int(d[k]) for d in a) for k in ('rchar','wchar','syscr','syscw')}
  with ExitStack() as context:
   def ticks():
    return [int(a) for a in Path('/proc/stat').read_text().splitlines()[cpu+1].split()[1:9]]
   def pressure(g=stack):
    return int((g/'cpu.pressure').read_text().splitlines()[0].split('total=')[1])
   def cores():
    lines=Path('/proc/stat').read_text().splitlines()
    return {j:[int(k) for k in lines[j+1].split()[1:9]] for j in (clientcpu,echocpu,cpu,drivercpu)}
   first4=cores()
   first=ticks()
   stalled=pressure()
   other={k:pressure(groups[k]) for k in ('client','echo','proxy','xray')}
   ioc=counts()
   peaks={k:context.enter_context((g/'memory.peak').open('r+')) for k,g in groups.items()}
   for f in peaks.values():f.write('0\n');f.flush();f.seek(0)
   start_at=time.monotonic_ns()
   initial={k:stat(v) for k,v in groups.items()}
   with concurrent.futures.ThreadPoolExecutor(1) as sampler:
    job=sampler.submit(probe,'load',rate,seconds)
    windows=[]
    per_unit=[]
    observed=[]
    pools=[]
    pss=[]
    breakdown=[]
    def footprint(pid):
     return int(Path(f'/proc/{pid}/smaps_rollup').read_text().split('\nPss:')[1].split()[0])
    while not job.done():
     rows=[l.split() for l in ns('ss','-Hnta').splitlines()]
     established=[line for line in rows if line[0]=='ESTAB']
     pools.append([sum(x[3].endswith(':'+str(port)) for x in established) for port in (7676,7677,7673,7680,7681,7682,7683)]+[sum(int(x[1])+int(x[2]) for x in established)])
     pair=[sum(footprint(pid) for pid in pids),footprint(server)]
     pss.append(sum(pair))
     breakdown.append([int((groups[k]/'memory.current').read_text()) for k in ('node','proxy','xray')]+pair)
     if len(breakdown)%8==3:event_samples.append(thread_classes())
     windows.append([round((time.monotonic_ns()-start_at)*1e-6,1),round((stat(stack)['usage_usec']-initial['node']['usage_usec'])/1000,1),round((pressure()-stalled)/1000,1),round((pressure(groups['client'])-other['client'])/1000,1)])
     per_unit.append([windows[-1][0],*[x for k in ('proxy','xray','client','echo') for x in (round((stat(groups[k])['usage_usec']-initial[k]['usage_usec'])/1000,1),round((pressure(groups[k])-other[k])/1000,1))]])
     observed.append((sum(fd(p) for p in pids),fd(server),max([int(v[1]) for v in rows if v[0]=='LISTEN']+[0]),sum(v[0]=='ESTAB' for v in rows),int(Path('/proc/meminfo').read_text().split('MemAvailable:')[1].split()[0])))
     try:job.result(timeout=.45)
     except concurrent.futures.TimeoutError:pass
    result=job.result()
   diffs=[v-u for u,v in zip(first,ticks())]
   deltas={j:[y-x for x,y in zip(first4[j],v)] for j,v in cores().items()}
   busy={j:round(100*(1-(v[3]+v[4]+v[7])/sum(v)),2) for j,v in deltas.items()}
   pressure_ms=(pressure()-stalled)/1000
   other={k:(pressure(groups[k])-v)/1000 for k,v in other.items()}
   delta={k:v-ioc[k] for k,v in counts().items()}
   final={k:stat(v) for k,v in groups.items()}
   end_at=time.monotonic_ns()
   used={k:dict(user_ms=(final[k]['user_usec']-initial[k]['user_usec'])/1000,system_ms=(final[k]['system_usec']-initial[k]['system_usec'])/1000,cpu_ms=(final[k]['usage_usec']-initial[k]['usage_usec'])/1000,peak_bytes=int(peaks[k].read()),throttled_us=final[k].get('throttled_usec',0)-initial[k].get('throttled_usec',0)) for k in groups}
   cpu_wait={'proxy':task_results(front_threads,sched_tasks(pids)),'xray':task_results(xray_threads,sched_tasks([server]))}
   assert result['requests']==rate*seconds and result['verified_bytes']==2*size*rate*seconds
   assert queues(ns)==before
   assert set(pids)==set(map(int,(group(front)/'cgroup.procs').read_text().split()))
   assert group(server)==groups['xray']
   rows=Path(f'/proc/{server}/root/tmp/bench-access.log').read_text().splitlines()
   for i,name in enumerate(('xhttp','grpc','vision','trojan')):
    matches=[r for r in rows if 'accepted' in r and '['+name+' ' in r and '127.0.0.1:7675' in r]
    sources=[re.findall(r'127\.0\.0\.\d+',r.partition('accepted')[0]) for r in matches]
    from collections import Counter
    print('route',kind,name,'expected','127.0.0.'+str(i+2),'sources',dict(Counter(str(a) for a in sources)))
    assert len(matches)==(12+(result['connections'] if i==transport[mode] else 0) if mode in transport else (48+result['connections'])//4) and all(s==['127.0.0.'+str(i+2)] for s in sources),(name,len(matches))
   memory={k:{line.split()[0]:int(line.split()[1]) for line in (g/'memory.stat').read_text().splitlines() if line.split()[0] in ('anon','file','kernel','sock','pagetables','shmem','slab')} for k,g in groups.items()}
   taskmem=[]
   for p in pids:
    taskmem.append({k:int(v.split()[0]) for line in Path(f'/proc/{p}/smaps_rollup').read_text().splitlines() if ':' in line for k,v in [line.split(':',1)] if k in ('Rss','Pss','Pss_Anon','Pss_File','Private_Dirty','Swap')})
   mappings=[]
   for p in pids:
    exe=os.readlink(f'/proc/{p}/exe')
    rolls=[]
    for line in Path(f'/proc/{p}/smaps').read_text().splitlines():
     if re.match('^[0-9a-f]+-[0-9a-f]+ ',line):
      active=line.endswith(' '+exe)
      if active:
       obj={'perm':line.split()[1],'offset':int(line.split()[2],16)}
       rolls.append(obj)
     elif active and line.partition(':')[0] in ('Size','Pss','Pss_File','Rss','FilePmdMapped','Anonymous','Shared_Clean','Private_Clean'):
      obj[line.partition(':')[0]]=int(line.split()[1])
    mappings.append(rolls)
   end_sched=scheduler()
   pages.append(anon_kib())
   xpages.append(anon_kib([server]))
   steady.append(idle_view())
   idle=[]
   after=[]

   for ix in range(4):
    if ix:time.sleep(1)

    extended={}
    for k in ('node','proxy','xray'):
     peaks[k].seek(0)
     h=stat(groups[k])
     extended[k]=[(h['usage_usec']-initial[k]['usage_usec'])/1000,int(peaks[k].read()),h.get('throttled_usec',0)-initial[k].get('throttled_usec',0)]
    after.append([round((time.monotonic_ns()-end_at)/1e6,1),extended,[]])
    idle.append({k:{line.split()[0]:int(line.split()[1]) for line in (groups[k]/'memory.stat').read_text().splitlines() if line.split()[0] in ('anon','file','kernel','sock')} for k in ('node','proxy','xray')})
   pages.append(anon_kib())
   xpages.append(anon_kib([server]))
   assert queues(ns)==before
   assert len(after)==4
   steady.append(idle_view())
  assert len(steady)==4
  cal_after=fixed_work('cpuafter')
  assert cal_before[1]==cal_after[1]
  tun_started=False
  if kind=='S' and tun_opt:
   assert group(front)==groups['proxy'] and os.readlink(f'/proc/{front}/ns/net')==net
   assert int(cmd('systemctl','show',prefix+'-front','-P','MainPID'))==front
   marker='SE opt-in Xray Tun combined adjacent canonical records'
   inv=cmd('systemctl','show',prefix+'-front','-P','InvocationID')
   assert re.fullmatch('[a-f0-9]{32}',inv)
   messages=cmd('journalctl','--no-pager','-o','cat','_SYSTEMD_INVOCATION_ID='+inv,'_PID='+str(front),'-g','^'+marker+'$',check=False)
   tun_started=marker in messages.splitlines()
   assert tun_started,'Candidate did not confirm Xray byte-stream mode'
  credit=0
  if kind=='S' and config[0]!='stock':
   assert group(front)==groups['proxy'] and os.readlink(f'/proc/{front}/ns/net')==net
   assert int(cmd('systemctl','show',prefix+'-front','-P','MainPID'))==front
   inv=cmd('systemctl','show',prefix+'-front','-P','InvocationID')
   assert re.fullmatch('[a-f0-9]{32}',inv)
   credit=(512 if config[0]=='large'else 256)*1024
   msg=cmd('journalctl','--no-pager','-o','cat','_SYSTEMD_INVOCATION_ID='+inv,'_PID='+str(front),'-g','^gRPC origin credit [0-9]+$',check=False)
   assert msg.splitlines()==['gRPC origin credit '+str(credit)],'Stream credit not confirmed by the candidate'
  return dict(kind=original,credit=credit,selected=wanted if original=='S'else[],executors=policy if original=='S'else'ordinary',events=event_samples,tun_started=tun_started,calibration=[cal_before,cal_after],steady=steady,front_sched=front_sched,slack_ns=sorted(slack_set),after=after,cpu_wait=cpu_wait,fgc=fgc,origin_sockets=pools,xpages=xpages,site_probe=site_probe,site_uds=uds_site,pages=pages,sched=[begin_sched,end_sched],idle=idle,site_selection=selection,maps=mappings,xray_gc=xgc,unix=not direct_tcp,core=cpu,per_unit=per_unit,stalls=windows,busy_pct=busy,steal_pct=100*diffs[7]/sum(diffs),cpu_pressure_ms=pressure_ms,pressure_detail_ms=other,breakdown=breakdown,pss_node_kib=pss,io=delta,memory_end=memory,smaps_kib=taskmem,resources=used,load=result,start=start_at,end=end_at,sample_peak=[max(x) for x in zip(*observed)][:4],host_available_min_kib=min(r[-1] for r in observed),processes=len(pids),fds=[fd(p) for p in pids],queues=before,limits=ns('sysctl','-n','net.core.somaxconn','net.ipv4.tcp_max_syn_backlog'),listeners=ns('ss','-Hlnt'))
 except BaseException:
  barrier.abort()
  journal()
  if kind=='N':print('nginx check failed',flush=True)
  raise
 finally:
  if units:cmd('systemctl','stop',*units,timeout=24,check=False)
  cmd('docker','stop','--timeout','2',nginx,anchor,check=False)
  assert sockets.resolve()==sockets and root.resolve()==root and sockets.parent==root
  for p in sockets.iterdir():
   assert p.name in ('vision.sock','trojan.sock') and p.is_socket() and not p.is_symlink()
   p.unlink()
  sockets.rmdir()
  assert sitepath.resolve()==sitepath and sitepath.parent==root
  for p in sitepath.iterdir():
   assert p.name=='test.sock' and p.is_socket() and not p.is_symlink()
   p.unlink()
  sitepath.rmdir()
  root.rmdir()
  events=Path('/sys/fs/cgroup',slice_name,'cgroup.events')
  if events.exists() and 'populated 0' in events.read_text():
   cmd('systemctl','stop',slice_name)
configs()
with concurrent.futures.ThreadPoolExecutor(2) as pool:
 jobs=[pool.submit(lane,i,k) for i,k in enumerate([left,right])]
 for j in concurrent.futures.as_completed(jobs):
  if j.exception():print('failure',type(j.exception()).__name__,flush=True)
 for j in jobs:print(json.dumps(j.result()),flush=True)
