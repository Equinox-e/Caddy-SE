"""Private fixture input, public measurement output; dedicated Linux load client."""
from pathlib import Path
import json,sys,subprocess as sp,time,hashlib,socket,threading,resource
root=Path('/opt/bedolaga-client');f=json.loads((root/'fixture-private.json').read_text())
identity={'fixture_pid':f['fixture_pid'],'control_token_sha256':hashlib.sha256(f['control_token'].encode()).hexdigest()}
def persist_result(value):
 temporary=root/'completed-worker-result-r3.tmp'
 temporary.write_text(json.dumps(value))
 temporary.chmod(0o600)
 temporary.replace(root/'completed-worker-result-r3.json')
persist_result(dict(identity,result_complete=False))
n=int(sys.argv[1]);seconds=int(sys.argv[2]);profile=sys.argv[3]
payload_size=int(sys.argv[4]);assert payload_size in (4096,16384,65536)
assert 6<=n<=1024 and 3<=seconds<=240 and profile in ('balanced','xhttp-heavy')
xray=root/'xray-prod-linux';generator=root/'vpn-generator'
assert hashlib.sha256(xray.read_bytes()).hexdigest()==__import__('os').environ['BEDOLAGA_XRAY_SHA256']
assert hashlib.sha256(generator.read_bytes()).hexdigest()==__import__('os').environ['BEDOLAGA_GENERATOR_SHA256']
resource.setrlimit(resource.RLIMIT_NOFILE,(8192,8192))
counts={'reality':n//3,'trojan':n//3,'xhttp':n-2*(n//3)} if profile=='balanced' else {'reality':int(n*.19),'trojan':int(n*.16)}
if profile=='xhttp-heavy':counts['xhttp']=n-counts['reality']-counts['trojan']
processes=[];logs=[];groups=[];samples=[];stop=threading.Event()
def sample():
 while not stop.is_set():
  memory={x.split(':')[0]:int(x.split()[1])*1024 for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith(('MemTotal:','MemAvailable:','SwapFree:'))}
  ticks=list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:]))
  rss=0
  for proc in processes:
   try:rss+=int(Path('/proc/'+str(proc.pid)+'/statm').read_text().split()[1])*4096
   except OSError:pass
  samples.append({'monotonic':time.monotonic(),'host_cpu_ticks':ticks,'memory':memory,'client_rss':rss})
  stop.wait(1)
try:
 for index,part in enumerate(('reality','xhttp','trojan')):
  template=json.loads(json.dumps(f['client_configs'][part]));template['outbounds'][0]['streamSettings'].setdefault('sockopt',{})['interface']='eth0'
  config={'log':template['log'],'inbounds':[],'outbounds':[],'routing':{'rules':[]}}
  for ordinal in range(counts[part]):
   port=20000+index*2500+ordinal;tag=part+'-client-'+str(ordinal)
   with socket.socket() as probe:probe.bind(('127.0.0.1',port))
   inbound=json.loads(json.dumps(template['inbounds'][0]));inbound.update(port=port,tag=tag)
   outbound=json.loads(json.dumps(template['outbounds'][0]));outbound['tag']=tag
   config['inbounds'].append(inbound);config['outbounds'].append(outbound);config['routing']['rules'].append({'type':'field','inboundTag':[tag],'outboundTag':tag})
   groups.append({'protocol':part,'socks':'127.0.0.1:'+str(port),'address':'127.0.0.1:'+str(19881 if part=='reality' else 19880),'inner_tls':part=='reality','connections':1})
  path=root/('client-'+part+'.json');path.write_text(json.dumps(config))
  check=sp.run([str(xray),'run','-test','-config',str(path)],capture_output=True);assert check.returncode==0,'client config rejected'
  log=(root/('client-'+part+'.log')).open('w');logs.append(log);processes.append(sp.Popen([str(xray),'run','-config',str(path)],stdout=log,stderr=sp.STDOUT))
 time.sleep(1);assert all(x.poll() is None for x in processes)
 mix=root/'groups.json';mix.write_text(json.dumps(groups))
 thread=threading.Thread(target=sample);thread.start()
 args=[str(generator),'-mix-config',str(mix),'-connections',str(n),'-size',str(payload_size),'-pipeline-depth','16','-ramp','50','-duration',str(seconds)+'s','-warmup-roundtrips','4','-settle','1s','-rate-kib','64','-control-interface','eth0','-control-url',f['control_url'],'-control-token',f['control_token']]
 args.extend(['-extra-pids',','.join(str(proc.pid) for proc in processes)])
 load=sp.run(args,capture_output=True,text=True,timeout=seconds+100)
 stop.set();thread.join();(root/'generator-last.log').write_text(load.stdout+'\n'+load.stderr)
 (root/'client-resource-samples.json').write_text(json.dumps(samples))
 if load.returncode:
  print(json.dumps({'generator_exit_code':load.returncode,'stderr':load.stderr.replace(f['control_token'],'REDACTED'),'client_samples':samples}));raise SystemExit(load.returncode)
 result=json.loads(load.stdout);result.pop('windows_proc_cpu_fields_available',None);result['linux_proc_cpu_fields_available']=True;result.update(linux_generator_sha256=hashlib.sha256(generator.read_bytes()).hexdigest(),linux_xray_sha256=hashlib.sha256(xray.read_bytes()).hexdigest(),external_client_interface='eth0',mixed_profile=profile,mixed_connection_counts=counts,configured_independent_outbounds=n,client_resource_samples=samples,client_topology='one application flow per unique stock Xray outbound; three shared Linux client processes',helper_lifecycle_variant='cache-v3' if f['variant'] in ('fd-handoff-lean-v1','fd-handoff-bbr-v1') else 'none')
 persist_result(dict(identity,result_complete=True,generator_returncode=load.returncode,result=result))
 print(json.dumps(result),flush=True)
finally:
 stop.set()
 for proc in processes:
  if proc.poll() is None:proc.terminate()
 for proc in processes:
  try:proc.wait(timeout=10)
  except sp.TimeoutExpired:proc.kill();proc.wait()
 for log in logs:log.close()
