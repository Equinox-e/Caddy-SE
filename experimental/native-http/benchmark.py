"""Run on an otherwise idle Linux cgroup-v2 benchmark host as root.

Images/paths are explicit arguments. Never use this against production.
"""
from pathlib import Path
import argparse,json,subprocess as sp,time,threading,os,hashlib,urllib.request,resource
a=argparse.ArgumentParser()
a.add_argument('--tool',required=True);a.add_argument('--caddy-image',required=True)
a.add_argument('--baseline-kind',choices=['caddy','native'],default='caddy')
a.add_argument('--baseline-image',required=True);a.add_argument('--nginx-image',required=True)
a.add_argument('--output',required=True);a.add_argument('--requests',type=int,default=500000)
a.add_argument('--rate',type=int,default=0,help='Absolute scheduled request rate;0 preserves closed-loop load')
a.add_argument('--client-netns',default='');a.add_argument('--client-address',default='127.0.0.1')
a.add_argument('--resume',action='store_true')
a.add_argument('--concurrencies',type=int,nargs='+',default=[50,200])
a.add_argument('--repeats',type=int,choices=[1,2,3],default=3)
a.add_argument('--proxy-cpus',default='')
a.add_argument('--origin-cpus',default='')
a.add_argument('--load-cpus',default='')
a.add_argument('--nginx-forwarding',choices=['default','matched'],default='default')
a.add_argument('--profile-seconds',type=int,default=0,
               help='Diagnostic run only: collect CPU profiles; not a final performance comparison')
args=a.parse_args();out=Path(args.output)
assert args.requests>0 and all(c>0 for c in args.concurrencies) and 0<=args.profile_seconds<=60 and 0<=args.rate<=10000000
if args.resume:assert out.exists() and not (out/'complete.json').exists()
else:assert not out.exists();out.mkdir(parents=True)
def run(command):return sp.check_output(command,text=True).strip()
if args.profile_seconds:a.error('Native C research engine does not expose Go pprof')
baseline_label='Native-HTTP-control' if args.baseline_kind=='native' else 'Caddy-L4'
images={'Native-HTTP-research':args.caddy_image,baseline_label:args.baseline_image,'nginx':args.nginx_image}
caddy={'admin':{'disabled':True},'apps':{'http':{'servers':{'bench':{'listen':[':18080'],'routes':[{'handle':[{'handler':'reverse_proxy','upstreams':[{'dial':'127.0.0.1:18081'}]}]}]}}}}}
if args.profile_seconds:caddy['admin']={'listen':'127.0.0.1:2019'}
(out/'caddy.json').write_text(json.dumps(caddy))
(out/'nginx.conf').write_text('master_process off; daemon off; worker_processes 1; pid /tmp/nginx.pid; error_log /dev/stderr warn; events {worker_connections 8192;} http {access_log off; client_body_temp_path /tmp/client; proxy_temp_path /tmp/proxy; fastcgi_temp_path /tmp/fastcgi; uwsgi_temp_path /tmp/uwsgi; scgi_temp_path /tmp/scgi; upstream origin {server 127.0.0.1:18081; keepalive 256;} server {listen 18080; location / {proxy_pass http://origin; proxy_http_version 1.1; proxy_set_header Connection "";}}}')
if args.nginx_forwarding=='matched':
 config_path=out/'nginx.conf';config_text=config_path.read_text();needle='proxy_set_header Connection "";'
 assert needle in config_text
 config_text=config_text.replace(needle,needle+' proxy_set_header Host $http_host; proxy_set_header X-Forwarded-For $remote_addr; proxy_set_header X-Forwarded-Proto $scheme; proxy_set_header X-Forwarded-Host $http_host; proxy_set_header Via "1.1 Caddy";');config_path.write_text(config_text)
def core_cpu():return {x.split()[0]:list(map(int,x.split()[1:9])) for x in Path('/proc/stat').read_text().splitlines() if x.startswith('cpu') and x[3:4].isdigit()}
def process_cpu(pid):
 fields=Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')',1)[1].split();return (int(fields[11])+int(fields[12]))/os.sysconf('SC_CLK_TCK')
origin_command=[args.tool,'-mode','origin']
if args.origin_cpus:origin_command=['taskset','-c',args.origin_cpus,*origin_command]
origin=sp.Popen(origin_command,stdout=sp.DEVNULL,stderr=sp.PIPE)
def rss(pid):
 data=dict(line.split(':',1) for line in Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines()[1:] if ':' in line)
 return int(data['Rss'].split()[0])*1024,int(data['Pss'].split()[0])*1024
results=json.loads((out/'results.json').read_text()) if args.resume else []
orders=[('nginx',baseline_label,'Native-HTTP-research'),(baseline_label,'Native-HTTP-research','nginx'),('Native-HTTP-research','nginx',baseline_label)][:args.repeats]
schedule=[(c,n) for c in args.concurrencies for order in orders for n in order]
assert len(results)<len(schedule) and all((r['concurrency'],r['variant'])==schedule[i] and r['errors']==0 and r['requests']==args.requests for i,r in enumerate(results))
skipped=0;retained_count=len(results)
try:
 time.sleep(1);assert origin.poll() is None
 for concurrency in args.concurrencies:
  for order in orders:
   for name in order:
    if skipped<retained_count:skipped+=1;continue
    config=out/('nginx.conf' if name=='nginx' else 'caddy.json')
    command=['docker','run','-d','--name','bedolaga-http-benchmark','--network','host','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','512m','--memory-swap','512m','--ulimit','nofile=1048576:1048576','--tmpfs','/tmp:rw,mode=1777','-v',str(config.resolve())+':/config/proxy.conf:ro']
    if args.proxy_cpus:command+=['--cpuset-cpus',args.proxy_cpus]
    if name=='nginx':command+=['--user','10001:10001','--entrypoint','/usr/sbin/nginx',images[name],'-c','/config/proxy.conf']
    elif name=='Native-HTTP-research' or (args.baseline_kind=='native' and name==baseline_label):command+=['--entrypoint','/native-http','--user','10001:10001',images[name],'18080','127.0.0.1','18081']
    else:command+=['--entrypoint','/caddy','--user','10001:10001','-e','XDG_CONFIG_HOME=/tmp/config','-e','XDG_DATA_HOME=/tmp/data',images[name],'run','--config','/config/proxy.conf']
    run(command)
    try:
     time.sleep(1);pid=int(run(['docker','inspect','-f','{{.State.Pid}}','bedolaga-http-benchmark']));assert pid>0
     image_id=run(['docker','inspect','-f','{{.Image}}','bedolaga-http-benchmark'])
     cg=Path('/sys/fs/cgroup')/Path(f'/proc/{pid}/cgroup').read_text().split('::',1)[1].strip().lstrip('/')
     status=Path(f'/proc/{pid}/status').read_text();uid=next(x.split(':')[1].split() for x in status.splitlines() if x.startswith('Uid:'));cap=next(x.split(':')[1].strip() for x in status.splitlines() if x.startswith('CapEff:'));assert uid==['10001']*4 and int(cap,16)==0
     samples=[];stop=threading.Event()
     def sample():
      while not stop.is_set():samples.append(rss(pid));stop.wait(.1)
     observer=threading.Thread(target=sample);observer.start()
     cpu=lambda:int(dict(x.split() for x in (cg/'cpu.stat').read_text().splitlines())['usage_usec'])
     host_before=list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:]));before=cpu();start=time.monotonic()
     load=[args.tool,'-url',f'http://{args.client_address}:18080/','-requests',str(args.requests),'-concurrency',str(concurrency)]
     if args.rate:load+=['-rate',str(args.rate)]
     if args.load_cpus:load=['taskset','-c',args.load_cpus,*load]
     if args.client_netns:load=['ip','netns','exec',args.client_netns,*load]
     profile_thread=None;profile_errors=[]
     if args.profile_seconds and name!='nginx':
      def profile():
       try:
        url=f'http://127.0.0.1:2019/debug/pprof/profile?seconds={args.profile_seconds}'
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url,timeout=args.profile_seconds+20) as response:
         (out/f'case{len(results)+1}-cpu.pprof').write_bytes(response.read())
       except Exception as error:profile_errors.append(str(error))
      profile_thread=threading.Thread(target=profile);profile_thread.start()
     cores_before=core_cpu();origin_before=process_cpu(origin.pid);children_before=resource.getrusage(resource.RUSAGE_CHILDREN)
     result=json.loads(run(load));elapsed=time.monotonic()-start;usage=(cpu()-before)/1e6
     if args.rate:
      assert result['offered_requests_per_second']==args.rate and 'scheduled_p99_ms' in result and 'queue_p99_ms' in result
     children_after=resource.getrusage(resource.RUSAGE_CHILDREN);origin_used=process_cpu(origin.pid)-origin_before;cores_after=core_cpu();core_observation={}
     for core,values in cores_before.items():
      delta=[b-a for a,b in zip(values,cores_after[core])];total=sum(delta);core_observation[core]={'ticks':delta,'busy_percent':100*(total-delta[3]-delta[4])/total if total else 0,'steal_percent':100*delta[7]/total if total else 0}
     result.update(origin_cpu_seconds=origin_used,generator_child_cpu_seconds=children_after.ru_utime+children_after.ru_stime-children_before.ru_utime-children_before.ru_stime,host_cpu_by_core=core_observation,nginx_forwarding=args.nginx_forwarding)

     if profile_thread:profile_thread.join();assert not profile_errors,profile_errors
     host_after=list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:]));host_delta=[b-a for a,b in zip(host_before,host_after)];stop.set();observer.join()
     assert result['errors']==0 and result['requests']==args.requests
     result.update(variant=name,image_id=image_id,proxy_cpu_seconds=usage,proxy_observation_seconds=elapsed,proxy_cpu_cores=usage/elapsed,proxy_rss_peak_bytes=max(x[0] for x in samples),proxy_pss_peak_bytes=max(x[1] for x in samples),proxy_cgroup_memory_peak_bytes=int((cg/'memory.peak').read_text()),proxy_cgroup_cpu_max=(cg/'cpu.max').read_text().strip(),tool_sha256=hashlib.sha256(Path(args.tool).read_bytes()).hexdigest(),cpu_scope='Proxy container only; warmup plus measured window. Origin/client separate; no CPU quota.',uid=uid,cap_eff=cap)
     result['host_steal_percent']=100*host_delta[7]/sum(host_delta[:8])
     result.update(proxy_cpuset=args.proxy_cpus,origin_cpuset=args.origin_cpus,load_cpuset=args.load_cpus,diagnostic_profile_seconds=args.profile_seconds)
     assert int(dict(x.split() for x in (cg/'memory.events').read_text().splitlines())['oom'])==0
     results.append(result)
     (out/'results.json').write_text(json.dumps(results,indent=2)+'\n')
     print(json.dumps({'case':len(results),'variant':name,'concurrency':concurrency,'rps':result['requests_per_second'],'errors':result['errors']}),flush=True)
    except Exception:
     (out/'failure-container.log').write_text(run(['docker','logs','bedolaga-http-benchmark']))
     raise
    finally:sp.run(['docker','rm','-f','bedolaga-http-benchmark'],stdout=sp.DEVNULL,check=True)
finally:
 origin.terminate();origin.wait(timeout=10)
assert len(results)==len(schedule)
(out/'complete.json').write_text(json.dumps({'complete':True,'cases':len(schedule),'diagnostic':True,'scope':'RESEARCH PILOT: native HTTP1 framing/header engine; TLS,logging,timeouts,lifecycle and full compatibility incomplete. HTTP/1.1 keepalive1024byte fixture. No product superiority claim.'},indent=2)+'\n')
