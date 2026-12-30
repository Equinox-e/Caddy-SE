"""Recompute the qualification criteria from raw isolated server pair samples."""
import json,math
from pathlib import Path
import sys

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


def compare(a,b):
 assert __debug__ and a['kind']=='S' and b['kind']in ('C','N')
 assert a['core']+b['core']==11 and a['core']in (5,6)
 assert a['site_probe']==b['site_probe']
 assert a['processes']==1 and b['processes']==(2 if b['kind']=='N'else 1)
 assert a['front_sched']==([3,0,100]if a['executors'] in ('process','front','front-vision','front-trojan') else[0,0,100]) and b['front_sched']==[0,0,100]
 assert a['load']['verified_bytes']==b['load']['verified_bytes']
 def measurements(v):
  session=v['load']
  st=v['resources']['node']
  assert v['unix'] and v['site_uds'] and str(v['xray_gc'])=='60' and v['slack_ns']==[500000]
  assert not any(v['queues'].values()) and not session['verified_close_resets']
  assert not any(v['resources'][k]['throttled_us'] for k in ('node','proxy','xray'))
  assert v['sample_peak'][0]<(1024 if v['kind']=='N' else 4096) and v['sample_peak'][1]<4096
  assert session['verified_bytes']==session['requests']*session['size_bytes']*2
  assert session['requests']==sum(q['requests']for q in session['routes'].values())
  assert v['host_available_min_kib']>=4000000
  speed=session['verified_bytes']*8000/session['elapsed_ns']
  assert abs(speed/session['actual_mbit_s']-1)<.0001
  calls=v['cpu_wait']['xray']
  res=dict(speed_mbit_s=speed,cpu_s=st['cpu_ms']/1000,peak_mib=st['peak_bytes']/1048576,
    p99_ms=session['latency']['total']['p99_us']/1000,pss_mib=max(v['pss_node_kib'])/1024,
    xray_reads=sum(t[10]for t in calls),xray_switches=sum(t[6]+t[7]for t in calls))
  assert all(t>0 and math.isfinite(t)for t in res.values())
  return res
 v,w=measurements(a),measurements(b)
 diff={k:100*(v[k]/w[k]-1)for k in v}
 assert abs(diff['speed_mbit_s'])<.5
 passed=v['cpu_s']<=.80*w['cpu_s']and v['peak_mib']<=.80*w['peak_mib']and v['p99_ms']<=w['p99_ms']
 return dict(order=''.join(x['kind']for x in sorted([a,b],key=lambda x:x['core'])),verified_bytes=a['load']['verified_bytes'],
             candidate=v,reference=w,change_pct=diff,passed=passed)
def analyze(records):
 assert __debug__ and len(records)==2
 scored=[]
 for lanes in records:
  assert len(lanes)==2
  a,t=sorted(lanes,key=lambda x:x['kind']!='S')
  scored.append(compare(a,t))
 assert scored[0]['order']==scored[1]['order'][::-1]
 assert scored[0]['verified_bytes']==scored[1]['verified_bytes']
 return {'both_passed':all(s['passed'] for s in scored),'pairs':scored}
if __name__=='__main__':
 assert __debug__
 report=json.loads(Path(sys.argv[1]).read_bytes())
 validate_settings(report)
 assert type(report['tun_stream'])==bool
 assert all(v['tun_started']==(report['tun_stream'] and v['kind']=='S')for pair in report['samples'] for v in pair)
 print(json.dumps(analyze(report['samples']),ensure_ascii=False,indent=2,allow_nan=False))
