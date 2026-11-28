"""Ephemeral isolated lab fixture; unchanged Xray, external Linux client.

Uses the verified local VPN setup driver for the existing identity/cgroup model.
Control requests only begin/end measurements or shut down this fixture. No
configuration, authentication tokens, or client credentials enter result files.
"""
from pathlib import Path
import os,json,time,secrets,sys,textwrap,http.server,hashlib

os.environ.update(BENCH_PROD_IDENTITY='1',BENCH_MEMORY_FROM_START='1',BENCH_MEMORY_SMAPS='1',BENCH_KERNEL='1',BENCH_KERNEL_LOADER='1',BENCH_IP_CHECK='1')
reference=Path(__file__).with_name('vpn-support.txt').read_text()
assert 'kernel_bidir' in reference and 'bidir-' in reference
exec(reference[:reference.index('cert=root/')],globals())
caddy=sys.argv[1];protocol=sys.argv[2];core='xray-prod';pp=caddy not in ('fd-handoff-lean-v1','fd-handoff-bbr-v1');rep=0;n=2
assert caddy in ('nginx-stream-v1','prod-a','fd-handoff-lean-v1')
assert protocol=='mixed'
cpu_limit=float(sys.argv[3]);assert cpu_limit in (.20,.23,.25,.26,.27,.28,.30,.32,.35)
assert caddy in ('fd-handoff-lean-v1','fd-handoff-bbr-v1') or cpu_limit==.35
xray_build=sys.argv[4];assert xray_build=='stock'
control=None;memory_observer=None;srv=None;helper_pid=None;fd_folder=None;xray_pid=None
try:
 exec(reference[reference.index('cert=root/'):reference.index('\n  bypass=direct_diagnostic')],globals())
 start=reference.index('  bypass=direct_diagnostic')
 end=reference.index('  run(role_args(',start)
 mixed_clients={};mixed_inbounds=[];mixed_routes=[];mixed_ports={}
 for index,part in enumerate(('reality','xhttp','trojan')):
  protocol=part
  exec(textwrap.dedent(reference[start:end]),globals())
  backend=19443+index;mixed_ports[part]=backend
  inbound=json.loads(json.dumps(server['inbounds'][0]));inbound['port']=backend;inbound['tag']=part;inbound['settings']['clients'][0]['email']='bench-'+part+'@local'
  mixed_inbounds.append(inbound)
  if index==0:combined_server=json.loads(json.dumps(server))
  client['outbounds'][0].pop('sendThrough',None)
  destinations=client['outbounds'][0]['settings']
  for destination in destinations.get('servers',destinations.get('vnext',[])):destination['address']='198.18.10.1'
  mixed_clients[part]=json.loads(json.dumps(client))
  route=json.loads(json.dumps(cconfig['apps']['layer4']['servers']['vpn']['routes'][('grpc','vision','xhttp','trojan').index('vision' if part=='reality' else part)]))
  route['handle'][0]['upstreams'][0]['dial']=['127.0.0.1:'+str(backend)];mixed_routes.append(route)
 protocol='mixed';server=combined_server
 server['inbounds']=mixed_inbounds+[b for b in server['inbounds'] if b.get('tag')=='api']
 serverfile=write('external-mixed-vpn-server.json',server)
 cconfig['apps']['layer4']['servers']['vpn']['listen']=['0.0.0.0:18443']
 cconfig['apps']['layer4']['servers']['vpn']['routes']=mixed_routes+[{'handle':[{'handler':'close'}]}]
 # The existing startup path removes local client execution, but still needs its variable.
 clientfile=write('external-mixed-last-client.json',client)
 # All controls use an exec-only loader; no BPF bootstrap/programs here.
 os.environ['BENCH_KERNEL']='0';kernel_loader=False
 cconfig['logging']['logs']['default']['level']='DEBUG'
 if caddy in ('fd-handoff-lean-v1','fd-handoff-bbr-v1'):
  fd_folder=root/'configs/external-fd-mixed-handoff';fd_folder.mkdir(exist_ok=True)
  assert not list(fd_folder.glob('*.sock')),'Previous socket owner requires inspection'
  os.chown(fd_folder,10004,10001);fd_folder.chmod(0o770)
  for route in cconfig['apps']['layer4']['servers']['vpn']['routes']:
   for handler in route['handle']:
    if handler['handler']=='proxy':
     handler['fd_handoff_socket']='/handoff/'+handler['upstreams'][0]['dial'][0].rsplit(':',1)[1]+'.sock';handler.pop('proxy_protocol',None);handler.pop('kernel_bidir',None)
  old_role_args=role_args
  def role_args(name,args):
   if name=='vpn-server.log' and '-test' not in args:
    return ['env','GOGC=50','setpriv','--reuid=10004','--regid=10001','--clear-groups','--no-new-privs',str(root/'bin/accept-handoff-multi-cache-v3'),str(fd_folder),','.join(map(str,mixed_ports.values())),*args]
   return old_role_args(name,args)
 selected_xray=root/'bin'/({'stock':'xray-prod','go127':'xray-stock26627-go127','pgo':'xray-stock26627-go127-pgo'}[xray_build])
 build_audit={}
 selected_hash='8ef87ac07f95617e094b8e9302ea3e0c2d0edaa7045d57b455fdee28b3c9e41e' if xray_build=='stock' else build_audit['variants'][selected_xray.name]['sha256']
 assert hashlib.sha256(selected_xray.read_bytes()).hexdigest()==selected_hash
 previous_role_args=role_args
 def role_args(name,args):
  if name=='vpn-server.log':args=[str(selected_xray),*args[1:]]
  return previous_role_args(name,args)
 if caddy=='nginx-stream-v1':
  kernel_loader=False
  config='master_process off; daemon off; worker_processes 1; pid /tmp/nginx.pid; error_log /dev/stderr warn; events {worker_connections 8192;} stream {map $ssl_preread_server_name $backend {'
  for route in mixed_routes:
   for sni in route['match'][0]['tls']['sni']:config+=sni+' '+route['handle'][0]['upstreams'][0]['dial'][0]+';'
  config+='default 127.0.0.1:1;} log_format bench \'{"source":"nginx-stream","client":"$remote_addr","upstream":"$upstream_addr","bytes_sent":$bytes_sent,"bytes_received":$bytes_received,"status":$status}\'; access_log /dev/stdout bench; server {listen 18443; ssl_preread on; proxy_pass $backend; proxy_protocol on; proxy_connect_timeout 5s; proxy_timeout 180s; proxy_half_close on;}}'
  cfile=str(root/'configs/external-nginx-stream.conf');Path(cfile).write_text(config)
 else:
  cfile=write('external-vpn-caddy.json',cconfig)
 startup=reference[end:reference.index("   generator=root/",end)]
 startup=startup.replace(";run([str(root/'bin/xray-prod'),'run','-test','-config',clientfile])",'')
 startup=startup.replace(";cli=spawn('vpn-client.log',[str(root/'bin/xray-prod'),'run','-config',clientfile])",'')
 # Preserve the nested try body while executing a single fixture startup.
 startup=startup.replace('  memory_observer=None\n  try:\n','')
 startup=textwrap.dedent(startup)
 lines=startup.splitlines()
 # Original driver has two-space loop statements and three-space try-body
 # statements. Normalize the removed try indentation without disturbing inner
 # conditionals.
 normalized=[]
 for line in lines:
  normalized.append(line[1:] if line.startswith(' ') else line)
 startup_fd='\n'.join(normalized)
 needle='run(dockerargs)'
 assert startup_fd.count(needle)==1
 startup_fd=startup_fd.replace(needle,"if caddy in ('fd-handoff-lean-v1','fd-handoff-bbr-v1'):dockerargs[2:2]=['--cap-drop','ALL','--security-opt','no-new-privileges','-e','CADDY_KERNEL_PEEK=1','-v',str(fd_folder)+':/handoff:ro']\n"+needle)
 startup_fd=startup_fd.replace('run(dockerargs)',"cpu_index=dockerargs.index('--cpus');del dockerargs[cpu_index:cpu_index+2]\nrun(dockerargs)")
 if caddy=='fd-handoff-bbr-v1':startup_fd=startup_fd.replace('run(dockerargs)',"dockerargs[2:2]=['-e','CADDY_FD_TCP_CONGESTION=bbr']\nrun(dockerargs)")
 if caddy=='nginx-stream-v1':
  startup_fd=startup_fd.replace('run(dockerargs)', "dockerargs[-1]='nginx@sha256:552e7481ca93ffccd046aa658dbbed22caefbc09c66fa7cd247cbb90b8a5c609'\ndockerargs[2:2]=['--cap-drop','ALL','--security-opt','no-new-privileges','--entrypoint','/usr/sbin/nginx']\ndockerargs.extend(['-c','/config/caddy.json'])\nrun(dockerargs)")
 startup_fd=startup_fd.replace('run(dockerargs)',"dockerargs[-1]=os.environ['BEDOLAGA_IMAGE_' + ('BASELINE' if caddy=='prod-a' else 'CANDIDATE') ] if caddy!='nginx-stream-v1' else dockerargs[-1]\nrun(dockerargs)")
 exec(startup_fd,globals())
 assert (cg/'cpu.max').read_text().strip()=='max 100000'
 xray_pid=srv.pid
 if caddy in ('fd-handoff-lean-v1','fd-handoff-bbr-v1'):
  helper_pid=srv.pid
  for line in (root/'results/vpn-server.log').read_text().splitlines():
   if line.startswith('{') and 'binary_child_pid' in line:xray_pid=json.loads(line)['binary_child_pid'];break
  assert xray_pid!=helper_pid,'Actual Xray child PID missing'
  assert Path(f'/proc/{xray_pid}/cgroup').read_text()==Path(f'/proc/{pid}/cgroup').read_text()==Path(f'/proc/{helper_pid}/cgroup').read_text()
  child_status=Path(f'/proc/{xray_pid}/status').read_text().splitlines()
  server_uid=next(l.split(':',1)[1].strip() for l in child_status if l.startswith('Uid:'))
  server_cap_eff=next(l.split(':',1)[1].strip() for l in child_status if l.startswith('CapEff:'))

 class CompleteMemoryObserver(MemoryObserver):
  def __init__(self,*args):
   super().__init__(*args);self.resources=[]
  def observe(self):
   while not self.done.is_set():
    try:
     processes=[process_memory(process) for process in self.pids]
     self.samples.append(tuple(process[self.field] for process in processes))
     process_ticks=[]
     for process in self.pids:
      fields=Path(f'/proc/{process}/stat').read_text().split(') ',1)[1].split();frequency=os.sysconf('SC_CLK_TCK')
      process_ticks.append({'user_seconds':int(fields[11])/frequency,'system_seconds':int(fields[12])/frequency})

     memory_stat={key:int(value) for key,value in (line.split() for line in (cg/'memory.stat').read_text().splitlines())}
     host={line.split(':')[0]:int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines() if line.startswith(('MemTotal:','MemAvailable:'))}
     self.resources.append({'time_monotonic':time.monotonic(),'process_cpu_totals':process_ticks,'xray_fd_count':len(list(Path(f'/proc/{xray_pid}/fd').iterdir())),'cgroup_cpu_stat':{key:int(value) for key,value in (line.split() for line in (cg/'cpu.stat').read_text().splitlines())},'combined_pss_bytes':sum(process['SmapsPss'] for process in processes),'cgroup_memory_current_bytes':int((cg/'memory.current').read_text()),'cgroup_memory_stat_bytes':{key:memory_stat[key] for key in ('anon','file','kernel','sock','slab','pagetables')},'host_nonavailable_memory_bytes':host['MemTotal']-host['MemAvailable']})
    except (OSError,KeyError,ValueError) as error:self.errors.append(type(error).__name__)
    self.done.wait(self.interval)
  def report(self):
   result=super().report();assert len(self.resources)==len(self.samples)
   result.update(resource_observer_version='mixed-memory-v1',resource_samples=self.resources,
    sampled_combined_pss_peak_bytes=max(sample['combined_pss_bytes'] for sample in self.resources),
    sampled_cgroup_memory_current_peak_bytes=max(sample['cgroup_memory_current_bytes'] for sample in self.resources),
    sampled_host_nonavailable_memory_peak_bytes=max(sample['host_nonavailable_memory_bytes'] for sample in self.resources),
    sampled_cgroup_stat_peak_bytes={key:max(sample['cgroup_memory_stat_bytes'][key] for sample in self.resources) for key in ('anon','file','kernel','sock','slab','pagetables')},
    resource_memory_scope='same combined app PSS/RSS; cgroup total includes charged cache/kernel/socket memory; host MemTotal-MemAvailable includes background/echo/control and is an available-memory pressure observation, not app allocation attribution')
   return result
 child_environment=dict(value.split('=',1) for value in Path(f'/proc/{xray_pid}/environ').read_bytes().decode().split('\0') if '=' in value)
 assert hashlib.sha256(Path(f'/proc/{xray_pid}/exe').read_bytes()).hexdigest()==selected_hash
 runtime_profile={key:child_environment.get(key,'unset') for key in ('GOGC','GOMEMLIMIT','GOMAXPROCS')}
 if caddy in ('fd-handoff-lean-v1','fd-handoff-bbr-v1'):assert runtime_profile['GOGC']=='50'
 memory_observer=CompleteMemoryObserver(pid,xray_pid)
 if helper_pid:memory_observer.pids=(*memory_observer.pids,helper_pid)
 memory_observer.start()
 token=secrets.token_urlsafe(32)
 state={};done=False
 hz=os.sysconf('SC_CLK_TCK')
 def process_times(process_pid):
  fields=Path(f'/proc/{process_pid}/stat').read_text().split(') ',1)[1].split()
  return {'user':int(fields[11])/hz,'system':int(fields[12])/hz}
 def snapshot():
  values=[int(x) for x in Path('/proc/stat').read_text().splitlines()[0].split()[1:]]
  cgroup_cpu_usage=int(dict(line.split() for line in (cg/'cpu.stat').read_text().splitlines())['usage_usec'])/1e6
  return {'cgroup_cpu_usage_seconds':cgroup_cpu_usage,'time_monotonic':time.monotonic(),'host_user_seconds':sum(values[:2])/hz,'host_system_irq_seconds':(values[2]+values[5]+values[6])/hz,'host_steal_seconds':values[7]/hz,'processes':{name:process_times(p) for name,p in [('caddy',pid),('xray',xray_pid),('echo',serverecho.pid),('tls_echo',tlsecho.pid),('reality_target',realitytarget.pid)]+([('fd_helper',helper_pid)] if helper_pid else [])}}
 def mixed_ip_query(peer):
  from types import SimpleNamespace
  answers={}
  for part in mixed_clients:
   response=sp.run([str(root/'bin'/core),'api','statsonlineiplist','--server=127.0.0.1:11085','-email','bench-'+part+'@local'],capture_output=True,text=True,timeout=5)
   answers[part]=response.returncode==0 and peer in response.stdout
  state['last_mixed_ip_proof']=answers
  return SimpleNamespace(returncode=0 if all(answers.values()) else 1,stdout=peer if all(answers.values()) else '',stderr='')
 class Handler(http.server.BaseHTTPRequestHandler):
  protocol_version="HTTP/1.1"
  def log_message(self,*args):pass
  def do_POST(self):
   global done
   request_started=time.monotonic()
   if not secrets.compare_digest(self.headers.get('Authorization',''),'Bearer '+token):self.send_error(403);return
   print(json.dumps({'control_event':'request','action':self.path,'monotonic':request_started}),flush=True)
   if self.path=='/begin':
    if 'begin' in state:self.send_error(409);return
    state['peer']=self.client_address[0]
    api=mixed_ip_query(self.client_address[0])
    (root/'configs/external-ip-proof-private.json').write_text(json.dumps({'api_exit_code':api.returncode,'control_peer':state['peer'],'api_stdout':api.stdout,'api_stderr':api.stderr}))
    state['original_ip_present']=api.returncode==0 and state['peer'] in api.stdout
    state['mixed_begin_ip_proof']=dict(state['last_mixed_ip_proof']);state['begin']=snapshot()
    payload={'accepted':True,'original_ip_present':state['original_ip_present']}
   elif self.path=='/end':
    if 'begin' not in state or 'end' in state:self.send_error(409);return
    state['end']=snapshot();a=state['begin'];b=state['end']
    payload={key:b[key]-a[key] for key in ('time_monotonic','host_user_seconds','host_system_irq_seconds','host_steal_seconds','cgroup_cpu_usage_seconds')}
    payload['server_observation_seconds']=payload.pop('time_monotonic')
    payload['process_cpu_seconds']={name:{k:b['processes'][name][k]-a['processes'][name][k] for k in ('user','system')} for name in a['processes']}
    payload['host_busy_cpu_seconds']=payload['host_user_seconds']+payload['host_system_irq_seconds']
    payload['host_cpu_includes_echo_and_control']=True
    payload['conservative_server_cpu_excluding_echo_user_seconds']=payload['host_busy_cpu_seconds']-sum(payload['process_cpu_seconds'][name]['user'] for name in ('echo','tls_echo','reality_target'))
    payload['kernel_cpu_included']=True;payload['original_ip_present']=state['original_ip_present']
    memory_observer.stop();payload.update(memory_observer.report())
    payload.update(variant=caddy,protocol=protocol,image_id=image_id,caddy_uid=caddy_uid,caddy_cap_eff=capability_effective,xray_uid=server_uid,xray_cap_eff=server_cap_eff,cpu_limit=None,cpu_mode='uncapped-measured',xray_memory_charged_from_start=True,cgroup_memory_peak=int((cg/'memory.peak').read_text()),cgroup_memory_events=(cg/'memory.events').read_text())
    api=mixed_ip_query(self.client_address[0])
    # Connections may already close at end; exact IP proof is collected during
    # the window through /ip below, never inferred from a closed user session.
    payload['end_online_ip_present']=state['peer'] in api.stdout
    payload['xray_sha256']=selected_hash;payload['xray_build_variant']=xray_build;payload['xray_source_unchanged']=True;payload['xray_runtime_env']=runtime_profile;payload['xray_nofile_limit_line']=next(line for line in Path(f'/proc/{xray_pid}/limits').read_text().splitlines() if line.startswith('Max open files'));payload['mixed_begin_ip_proof']=state['mixed_begin_ip_proof'];payload['backend_ports']=mixed_ports
    payload['fd_helper_included']=bool(helper_pid)
    if helper_pid:payload['fd_helper_sha256']=hashlib.sha256((root/'bin/accept-handoff-multi-cache-v3').read_bytes()).hexdigest()
    payload['cpu_scope']='caddy+xray-server'+('+fd-helper' if helper_pid else '')
    payload['shared_cgroup_cpu_max']=(cg/'cpu.max').read_text().strip();payload['caddy_socket_cc']='bbr' if caddy=='fd-handoff-bbr-v1' else 'default'
    if helper_pid:payload['sampled_fd_helper_rss_peak_bytes']=max(sample[2] for sample in memory_observer.samples)
    payload['xray_sha256']=selected_hash
    (root/'results/external-mixed-server-window.json').write_text(json.dumps(payload)+'\n')
   elif self.path=='/ip':
    api=mixed_ip_query(self.client_address[0])
    payload={'original_ip_present':self.client_address[0] in api.stdout,'api_exit_code':api.returncode}
   elif self.path=='/diag':
    sockets=sp.run(['ss','-tnimpo','( sport = :18443 or dport = :18443 or sport = :19443 or dport = :19443 )'],capture_output=True,text=True,timeout=5)
    (root/'results/external-failure-sockets.txt').write_text(sockets.stdout+sockets.stderr)
    payload={'collected':sockets.returncode==0}
   elif self.path=='/shutdown':done=True;payload={'accepted':True}
   else:self.send_error(404);return
   body=json.dumps(payload).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
   print(json.dumps({'control_event':'response','action':self.path,'elapsed_seconds':time.monotonic()-request_started}),flush=True)
 control=http.server.ThreadingHTTPServer(('0.0.0.0',18999),Handler);control.timeout=1
 descriptor={'fixture_pid':os.getpid(),'control_url':'http://198.18.10.1:18999','control_token':token,'client_configs':mixed_clients,'backend_ports':mixed_ports,'protocol':protocol,'variant':caddy,'image_id':image_id,'cpu_limit':None,'cpu_mode':'uncapped-measured'}
 ready=root/'configs/external-fixture-private.json';ready.write_text(json.dumps(descriptor));ready.chmod(0o600)
 print('External fixture ready',caddy,protocol,flush=True)
 deadline=time.monotonic()+900
 while not done and time.monotonic()<deadline:control.handle_request()
finally:
 if control:control.server_close()
 if memory_observer:
  memory_observer.stop()
  try:diagnostic=memory_observer.report()
  except Exception as error:diagnostic={'resource_report_error':type(error).__name__}
  diagnostic.update(variant=caddy,protocol=protocol,measurement_began='begin' in globals().get('state',{}),xray_runtime_env=globals().get('runtime_profile',{}))
  (root/'results/external-lean-cache-resource-final.json').write_text(json.dumps(diagnostic)+'\n')
 if srv:
  if srv.poll() is None:os.kill(srv.pid,signal.SIGCONT);srv.terminate();srv.wait(timeout=10)
  time.sleep(5)
  trace=sp.run(['docker','logs','caddy-benchmark'],capture_output=True,text=True)
  (root/'results/external-mixed-caddy-trace.jsonl').write_text(trace.stdout+trace.stderr)
  sp.run(['docker','rm','-f','caddy-benchmark'],stdout=sp.DEVNULL,stderr=sp.DEVNULL)
 for name in ('serverecho','tlsecho','realitytarget'):
  p=globals().get(name)
  if p:p.terminate();p.wait(timeout=10)
 if 'key_owner' in globals():os.chown(key,*key_owner)
 (root/'configs/external-fixture-private.json').unlink(missing_ok=True)

 if fd_folder:
  for backend in mixed_ports.values():(fd_folder/(str(backend)+'.sock')).unlink(missing_ok=True)
