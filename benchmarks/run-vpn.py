"""Local fixture orchestration. Private inputs stay under private lab paths."""
from pathlib import Path
import subprocess as sp,os,json,time,hashlib,urllib.request,sys
variant=sys.argv[1];n=int(sys.argv[2]);profile=sys.argv[3];seconds=int(sys.argv[4])
assert variant in ('prod-a','fd-handoff-lean-v1','nginx-stream-v1')
root=Path('/opt/bedolaga-bench');client=Path('/opt/bedolaga-client')
assert not (root/'configs/external-fixture-private.json').exists()
env=dict(os.environ)
env['BEDOLAGA_XRAY_SHA256']=hashlib.sha256((client/'xray-prod-linux').read_bytes()).hexdigest()
env['BEDOLAGA_GENERATOR_SHA256']=hashlib.sha256((client/'vpn-generator').read_bytes()).hexdigest()
fixture=sp.Popen([sys.executable,str(root/'vpn-fixture.py'),variant,'mixed','.35','stock'],env=env,stdout=(root/'results/fixture.log').open('w'),stderr=sp.STDOUT)
descriptor=None
try:
 for _ in range(60):
  if (root/'configs/external-fixture-private.json').exists():break
  assert fixture.poll() is None,'Fixture failed; inspect private fixture.log'
  time.sleep(1)
 else:raise RuntimeError('Fixture readiness failed')
 descriptor=json.loads((root/'configs/external-fixture-private.json').read_text())
 (client/'fixture-private.json').write_text(json.dumps(descriptor));(client/'fixture-private.json').chmod(0o600)
 observation=sp.run(['ip','netns','exec','bedolaga-load',sys.executable,str(client/'vpn-worker.py'),str(n),str(seconds),profile,'4096'],env=env,capture_output=True,text=True,timeout=seconds+180)
 saved=json.loads((client/'completed-worker-result-r3.json').read_text())
 assert saved['fixture_pid']==descriptor['fixture_pid'] and saved['control_token_sha256']==hashlib.sha256(descriptor['control_token'].encode()).hexdigest()
 assert saved['result_complete'] is True and saved['generator_returncode']==0
 result=saved['result'];assert result['errors']==result['late_starts']==0 and result['opened']==n
 result['observer_returncode']=observation.returncode
 (root/'results'/f'{variant}-{profile}-{n}-{time.time_ns()}.json').write_text(json.dumps(result,indent=2)+'\n')
 print(json.dumps({'variant':variant,'opened':n,'gbps':result['gbps'],'p99_upper_ms':result['roundtrip_p99_ms_upper_bound']}))
finally:
 if descriptor:
  request=urllib.request.Request(descriptor['control_url']+'/shutdown',method='POST',headers={'Authorization':'Bearer '+descriptor['control_token']})
  urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request,timeout=10).read()
 else:fixture.terminate()
 fixture.wait(timeout=30)
