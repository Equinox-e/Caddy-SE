"""Isolated Linux/Docker root-image lifecycle probe with unchanged stock Xray.

Run as root on a test host. Output contains private generated fixture secrets.
This tests the actual /caddy vpn entrypoint, not direct helper execution.
"""
import argparse, copy, hashlib, json, os
from pathlib import Path
import secrets, signal, socket, ssl, struct, subprocess, threading, time
import urllib.request
import urllib.error

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--image',required=True)
p.add_argument('--frontend',choices=('native','native-aux','go'),default='native',
               help='Go profile retains default logging, HTTP, admin and an auxiliary TCP route')
p.add_argument('--caddy',type=Path,help='Expected Caddy executable, required for the Go profile')
p.add_argument('--caddy-override',action='store_true',help='Mount the supplied source-built Caddy over /caddy; not an unmodified-image test')
p.add_argument('--reload-check',action='store_true',help='Exercise safe reload and rejected backend-incompatible mutations in the Go profile')
for name in ('router','supervisor','xray','output'):p.add_argument('--'+name,type=Path,required=True)
a=p.parse_args();assert os.geteuid()==0
assert not a.reload_check or a.frontend=='go'
assert not a.caddy_override or a.caddy
assert a.image.startswith('sha256:') and len(a.image)==71,'Use immutable image ID'
a.output.mkdir(exist_ok=False);a.output.chmod(0o755)
hashes={key:hashlib.sha256(getattr(a,key).read_bytes()).hexdigest() for key in ('router','supervisor','xray')}
if a.frontend=='go':
 assert a.caddy and a.caddy.is_file(),'--caddy is required for the Go profile'
 hashes['caddy']=hashlib.sha256(a.caddy.read_bytes()).hexdigest();del hashes['router']
frontend_role='caddy' if a.frontend=='go' else 'router'
assert hashes['xray']=='8ef87ac07f95617e094b8e9302ea3e0c2d0edaa7045d57b455fdee28b3c9e41e'
def run(args):return subprocess.check_output(args,text=True,stderr=subprocess.STDOUT,timeout=20).strip()
info=json.loads(run(['docker','image','inspect',a.image]))[0]
assert info['Id']==a.image and info['Config']['User']=='10001:10001'
assert info['Config']['Entrypoint']==['/caddy']
def available_port():
 with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def running(pid):
 try:return Path(f'/proc/{pid}/stat').read_text().split(') ',1)[1][0]!='Z'
 except FileNotFoundError:return False
def exact(s,size):
 data=b''
 while len(data)<size:
  part=s.recv(size-len(data))
  if not part:raise RuntimeError('Early EOF')
  data+=part
 return data

origin=socket.socket();origin.bind(('127.0.0.1',0));origin.listen(16);origin.settimeout(.2)
origin_port=origin.getsockname()[1];finished=threading.Event()
echo_workers=[]
def echo_connection(c):
 with c:
  c.settimeout(.2)
  while not finished.is_set():
   try:
    data=c.recv(65536)
    if not data:break
    c.sendall(data)
   except socket.timeout:continue
   except OSError:break

def echo():
 while not finished.is_set():
  try:c,_=origin.accept()
  except socket.timeout:continue
  worker=threading.Thread(target=echo_connection,args=(c,),daemon=True)
  echo_workers.append(worker);worker.start()
thread=threading.Thread(target=echo,daemon=True);thread.start();rows=[]
try:
 for case in ('term','int','backend-kill','broker-kill'):
  directory=a.output/case;directory.mkdir();os.chown(directory,10001,10001)
  tmp=directory/'runtime-tmp';tmp.mkdir();tmp.chmod(0o700);os.chown(tmp,10001,10001)
  cert,key=directory/'cert.pem',directory/'key.pem'
  subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(key),'-out',str(cert),'-subj','/CN=client.example','-days','1'],check=True,capture_output=True)
  password=secrets.token_hex(24);backend_port,front_port,socks_port=[available_port() for _ in range(3)]
  assert len({backend_port,front_port,socks_port,origin_port})==4
  server={'log':{'access':'/config/access.log','loglevel':'error'},'inbounds':[{'listen':'127.0.0.1','port':backend_port,'protocol':'trojan','settings':{'clients':[{'password':password,'email':'probe@local'}]},'streamSettings':{'network':'tcp','security':'tls','sockopt':{'acceptProxyProtocol':True},'tlsSettings':{'certificates':[{'certificateFile':'/config/cert.pem','keyFile':'/config/key.pem'}]}}}],'outbounds':[{'protocol':'freedom','settings':{'finalRules':[{'action':'allow','network':'tcp','ip':['127.0.0.1/32'],'port':str(origin_port)}]}}]}
  front={'admin':{'disabled':True},'logging':{'logs':{'default':{'level':'ERROR'}}},'apps':{'layer4':{'servers':{'vpn':{'listen':['127.0.0.1:'+str(front_port)],'routes':[{'match':[{'tls':{'sni':['client.example']}}],'handle':[{'handler':'proxy','proxy_protocol':'v2','upstreams':[{'dial':['127.0.0.1:'+str(backend_port)]}]}]},{'handle':[{'handler':'close'}]}]}}}}}
  if a.frontend=='go':
   http_port,admin_port=[available_port() for _ in range(2)]
   assert len({backend_port,front_port,socks_port,origin_port,http_port,admin_port})==6
   front['admin']={'listen':'127.0.0.1:'+str(admin_port)};del front['logging']
   front['apps']['http']={'servers':{'probe':{'listen':['127.0.0.1:'+str(http_port)],'routes':[{'handle':[{'handler':'static_response','body':'managed-http-ok'}]}]}}}
   front['apps']['layer4']['servers']['vpn']['matching_timeout']='3s'
   front['apps']['layer4']['servers']['vpn']['routes'].insert(1,{'match':[{'tls':{'sni':['aux.example']}}],'handle':[{'handler':'proxy','upstreams':[{'dial':['127.0.0.1:'+str(origin_port)]}]}]})
  if a.frontend=='native-aux':
   del front['logging']
   front['apps']['layer4']['servers']['vpn']['routes'].insert(1,{'match':[{'tls':{'sni':['aux.example']}}],'handle':[{'handler':'proxy','upstreams':[{'dial':['127.0.0.1:'+str(origin_port)]}]}]})
  client={'log':{'loglevel':'error'},'inbounds':[{'listen':'127.0.0.1','port':socks_port,'protocol':'socks','settings':{'auth':'noauth','udp':False}}],'outbounds':[{'protocol':'trojan','settings':{'servers':[{'address':'127.0.0.1','port':front_port,'password':password}]},'streamSettings':{'network':'tcp','security':'tls','tlsSettings':{'serverName':'client.example','pinnedPeerCertSha256':hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).hexdigest()}}}]}
  for name,value in (('xray.json',server),('caddy.json',front),('client.json',client)):(directory/name).write_text(json.dumps(value))
  for path in (cert,key,directory/'xray.json',directory/'caddy.json',directory/'client.json'):path.chmod(0o600);os.chown(path,10001,10001)
  inputs={name:hashlib.sha256((directory/name).read_bytes()).hexdigest() for name in ('xray.json','caddy.json')}
  name='bedolaga-container-lifecycle-'+secrets.token_hex(6)
  connection=client_proc=None;processes={};created=False;started=time.monotonic()
  with (directory/'client.log').open('w') as client_log:
   try:
    override=['-v',str(a.caddy.resolve())+':/caddy:ro','-v',str(a.router.resolve())+':/native-router:ro'] if a.caddy_override else []
    run(['docker','run','-d','--name',name,'--network','host','--memory','512m','--memory-swap','512m','--cap-drop','ALL','--security-opt','no-new-privileges','-v',str(directory.resolve())+':/config','-v',str(tmp.resolve())+':/tmp','-v',str(a.xray.resolve())+':/stock-xray:ro',*override,a.image,'vpn','--config','/config/caddy.json','--xray-config','/config/xray.json','--xray','/stock-xray'])
    created=True
    client_proc=subprocess.Popen([str(a.xray.resolve()),'run','-config',str(directory/'client.json')],stdout=client_log,stderr=client_log)
    deadline=time.monotonic()+12
    while time.monotonic()<deadline:
     state=json.loads(run(['docker','inspect',name]))[0];assert state['State']['Running'],'Runtime exited during startup'
     router_pid=state['State']['Pid']
     cg=Path('/sys/fs/cgroup'+Path(f'/proc/{router_pid}/cgroup').read_text().split('0::')[1].strip())
     observed={}
     for pid in (cg/'cgroup.procs').read_text().split():
      try:observed[hashlib.sha256(Path(f'/proc/{pid}/exe').read_bytes()).hexdigest()]=int(pid)
      except FileNotFoundError:pass
     if set(observed)==set(hashes.values()):
      processes={key:observed[sha] for key,sha in hashes.items()}
      try:connection=socket.create_connection(('127.0.0.1',socks_port),timeout=1);break
      except OSError:pass
     assert client_proc.poll() is None,'Client stopped during startup'
     time.sleep(.03)
    assert connection and len(processes)==3,'Readiness timeout'
    assert processes[frontend_role]==router_pid,'Unexpected PID1 frontend executable'
    assert state['HostConfig']['CapDrop']==['ALL'] and state['HostConfig']['SecurityOpt']==['no-new-privileges']
    assert state['HostConfig']['Memory']==state['HostConfig']['MemorySwap']==512*1024*1024
    runtime_audit=[]
    for key,pid in processes.items():
     fields=dict(line.split(':',1) for line in Path(f'/proc/{pid}/status').read_text().splitlines() if ':' in line)
     assert fields['Uid'].split()==['10001']*4 and int(fields['CapEff'],16)==0 and fields['NoNewPrivs'].strip()=='1' and fields['Seccomp'].strip()=='2'
     assert not any(value.startswith((b'GOGC=',b'GOMEMLIMIT=',b'CADDY_KERNEL_PEEK=')) for value in Path(f'/proc/{pid}/environ').read_bytes().split(b'\0'))
     runtime_audit.append({'role':key,'pid':pid,'exe_sha256':hashes[key],'uid':10001,'cap_eff':0,'nnp':1,'seccomp':2})
    connection.settimeout(5);connection.sendall(b'\x05\x01\x00');assert exact(connection,2)==b'\x05\x00'
    connection.sendall(b'\x05\x01\x00\x01\x7f\x00\x00\x01'+struct.pack('!H',origin_port))
    reply=exact(connection,4);assert reply[:3]==b'\x05\x00\x00'
    assert reply[3] in (1,4);exact(connection,6 if reply[3]==1 else 18)
    # Stock Trojan coalesces the initial application write into its request
    # header buffer. Establish that request with4KiB before the larger stream.
    payload=secrets.token_bytes(65536);connection.sendall(payload[:4096])
    assert exact(connection,4096)==payload[:4096],'Initial payload mismatch'
    connection.sendall(payload[4096:]);assert exact(connection,len(payload)-4096)==payload[4096:],'Stream payload mismatch'
    access=directory/'access.log';deadline=time.monotonic()+3
    while time.monotonic()<deadline and (not access.exists() or 'email: probe@local' not in access.read_text()):time.sleep(.02)
    accepted=[line for line in access.read_text().splitlines() if 'accepted' in line]
    assert accepted and all('127.0.0.1:' in line and 'email: probe@local' in line for line in accepted)
    logs=run(['docker','logs',name]);records=[json.loads(line) for line in logs.splitlines() if line.startswith('{')]
    assert any('native_frontend_pid' in record for record in records)==(a.frontend!='go')
    assert any(record.get('backend_port')==backend_port and 'injected_fd' in record for record in records)
    mixed_checks={}
    if a.frontend=='native-aux':
     context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);context.check_hostname=False;context.verify_mode=ssl.CERT_NONE
     incoming,outgoing=ssl.MemoryBIO(),ssl.MemoryBIO();tls=context.wrap_bio(incoming,outgoing,server_side=False,server_hostname='aux.example')
     try:tls.do_handshake()
     except ssl.SSLWantReadError:pass
     hello=outgoing.read();assert hello
     # The auxiliary service receives every original ClientHello byte without
     # PROXY framing or accidental diversion into the managed Xray listener.
     with socket.create_connection(('127.0.0.1',front_port),timeout=3) as auxiliary:
      auxiliary.sendall(hello);assert exact(auxiliary,len(hello))==hello
     connection.sendall(payload[:4096]);assert exact(connection,4096)==payload[:4096]
     assert any(record.get('msg')=='native frontend ready' and record.get('level')=='info' for record in records)
     mixed_checks={'auxiliary_unread_clienthello_verified':True,'vpn_survives_auxiliary_request':True,'default_info_logging_verified':True}
    if a.frontend=='go':
     # Read the actual running configuration, rather than only the input file.
     with urllib.request.urlopen('http://127.0.0.1:'+str(http_port)+'/',timeout=3) as response:
      assert response.status==200 and response.read()==b'managed-http-ok'
     with urllib.request.urlopen('http://127.0.0.1:'+str(admin_port)+'/config/',timeout=3) as response:active=json.load(response)
     routes=active['apps']['layer4']['servers']['vpn']['routes']
     assert routes[0]['handle'][0]['fd_handoff_socket'].endswith('/'+str(backend_port)+'.sock')
     assert 'proxy_protocol' not in routes[0]['handle'][0]
     assert routes[1]==front['apps']['layer4']['servers']['vpn']['routes'][1]
     context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);context.check_hostname=False;context.verify_mode=ssl.CERT_NONE
     incoming,outgoing=ssl.MemoryBIO(),ssl.MemoryBIO();tls=context.wrap_bio(incoming,outgoing,server_side=False,server_hostname='aux.example')
     try:tls.do_handshake()
     except ssl.SSLWantReadError:pass
     hello=outgoing.read();assert hello
     # The auxiliary service receives every original ClientHello byte without
     # PROXY framing or accidental diversion into the managed Xray listener.
     with socket.create_connection(('127.0.0.1',front_port),timeout=3) as auxiliary:
      auxiliary.sendall(hello);assert exact(auxiliary,len(hello))==hello
     connection.sendall(payload[:4096]);assert exact(connection,4096)==payload[:4096]
     mixed_checks={'http_response_verified':True,'admin_read_verified':True,'managed_route_converted':True,'auxiliary_route_unchanged':True,'auxiliary_unread_clienthello_verified':True,'vpn_survives_control_requests':True}
     if a.reload_check:
      admin='http://127.0.0.1:'+str(admin_port)
      def request(path,method='GET',value=None):
       data=json.dumps(value).encode() if value is not None else None
       req=urllib.request.Request(admin+path,data=data,method=method,headers={'Content-Type':'application/json'})
       with urllib.request.urlopen(req,timeout=5) as response:return response.read(),dict(response.headers)
      def verify_reload(body):
       current,_=request('/config/');current=json.loads(current)
       route=current['apps']['layer4']['servers']['vpn']['routes'][0]['handle'][0]
       assert 'fd_handoff_socket' in route and 'proxy_protocol' not in route,'Reload lost managed handoff'
       with urllib.request.urlopen('http://127.0.0.1:'+str(http_port)+'/',timeout=3) as response:assert response.read()==body.encode()
       connection.sendall(payload[:4096]);assert exact(connection,4096)==payload[:4096],'Existing VPN broken by reload'
       with socket.create_connection(('127.0.0.1',socks_port),timeout=3) as fresh:
        fresh.sendall(b'\x05\x01\x00');assert exact(fresh,2)==b'\x05\x00'
        fresh.sendall(b'\x05\x01\x00\x01\x7f\x00\x00\x01'+struct.pack('!H',origin_port))
        reply=exact(fresh,4);assert reply[:3]==b'\x05\x00\x00' and reply[3] in (1,4)
        exact(fresh,6 if reply[3]==1 else 18);fresh.sendall(payload[:4096]);assert exact(fresh,4096)==payload[:4096],'New VPN broken by reload'
       return current
      reloaded=copy.deepcopy(front);reloaded['apps']['http']['servers']['probe']['routes'][0]['handle'][0]['body']='reloaded-original'
      request('/load','POST',reloaded);current=verify_reload('reloaded-original')
      request('/load','POST',current);verify_reload('reloaded-original')
      request('/config/apps/http/servers/probe/routes/0/handle/0/body','PATCH','reloaded-patch');verify_reload('reloaded-patch')
      def rejected(path,method,value):
       before,headers=request('/config/')
       try:request(path,method,value)
       except urllib.error.HTTPError as error:assert error.code==400
       else:raise AssertionError('Backend-incompatible reload accepted')
       after,new_headers=request('/config/')
       assert headers.get('Etag') and before==after and headers.get('Etag')==new_headers.get('Etag'),'Rejected mutation changed config or ETag'
       verify_reload('reloaded-patch')
      incompatible=copy.deepcopy(reloaded)
      incompatible['apps']['layer4']['servers']['vpn']['routes'][0]['handle'][0]['upstreams'][0]['dial']=['127.0.0.1:'+str(backend_port+1)]
      rejected('/load','POST',incompatible)
      invalid_http=copy.deepcopy(current)
      invalid_http['apps']['http']['servers']['probe']['routes'][0]['handle'][0]['handler']='missing_reload_probe_module'
      rejected('/load','POST',invalid_http)
      rejected('/config/apps/layer4/servers/vpn/routes/0/handle/0/fd_handoff_socket','PATCH','/tmp/unmanaged.sock')
      original_backend=(directory/'xray.json').read_bytes()
      try:
       (directory/'xray.json').write_bytes(original_backend+b'\n')
       rejected('/load','POST',current)
      finally:(directory/'xray.json').write_bytes(original_backend)
      mixed_checks.update(original_json_reload=True,runtime_json_roundtrip=True,partial_config_reload=True,existing_and_new_vpn_after_reload=True,incompatible_port_rejected=True,invalid_http_module_rejected=True,unknown_socket_rejected=True,backend_source_change_rejected=True,rejected_config_and_etag_preserved=True)
    if case in ('term','int'):run(['docker','kill','--signal','TERM' if case=='term' else 'INT',name])
    else:os.kill(processes['xray' if case=='backend-kill' else 'supervisor'],signal.SIGKILL)
    code=int(run(['docker','wait',name]));deadline=time.monotonic()+3
    while time.monotonic()<deadline and any(running(pid) for pid in processes.values()):time.sleep(.02)
    with socket.socket() as check:check.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);check.bind(('127.0.0.1',front_port))
    remaining=sorted(str(path.relative_to(tmp)) for path in tmp.rglob('*'))
    unchanged=all(hashlib.sha256((directory/file).read_bytes()).hexdigest()==sha for file,sha in inputs.items())
    row={'case':case,'frontend':a.frontend,'mixed_profile_checks':mixed_checks,'exit_code':code,'seconds':time.monotonic()-started,'payload_verified':True,'original_ip_present':True,'native_injection_verified':True,'source_configs_unchanged':unchanged,'image':a.image,'processes':runtime_audit,'remaining_runtime_paths':remaining,'listener_released':True,'all_processes_stopped':not any(running(pid) for pid in processes.values())}
    row['passed']=(code==0 if case in ('term','int') else code!=0) and unchanged and not remaining and row['all_processes_stopped']
    rows.append(row);(a.output/'results.json').write_text(json.dumps(rows,indent=2));print(json.dumps({'case':case,'passed':row['passed'],'exit_code':code}),flush=True)
   finally:
    if connection:connection.close()
    if client_proc:
     if client_proc.poll() is None:client_proc.terminate()
     try:client_proc.wait(timeout=4)
     except subprocess.TimeoutExpired:client_proc.kill();client_proc.wait()
    if created:
     (directory/'runtime.log').write_text(run(['docker','logs',name]))
     subprocess.run(['docker','rm','-f',name],capture_output=True)
 terminal={'complete':True,'cases':len(rows),'all_checks_passed':all(r['passed'] for r in rows),'frontend':a.frontend,'image':a.image,'hashes':hashes,'protocol':'trojan/tcp/tls','container_entrypoint_test':True,'unmodified_image':not a.caddy_override,'frontend_reload_checks':a.reload_check,'capacity_or_backend_restart_qualified':False}
 (a.output/'terminal.json').write_text(json.dumps(terminal,indent=2));print(json.dumps(terminal),flush=True)
 assert terminal['all_checks_passed']
finally:
 finished.set();thread.join(timeout=1);origin.close()
 for worker in echo_workers:worker.join(timeout=1)
