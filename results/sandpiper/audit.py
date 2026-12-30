"""Recompute both pass decisions offline, using the unrounded cgroup and client measurements."""
import hashlib
import json
from pathlib import Path
import math
import csv
root=Path(__file__).resolve().parent
def check(ok,what):
    if not ok: raise ValueError(what)
def groups(row):
    q=row["load"]
    s=row['resources']
    check(row['processes']==1 and row['steal_pct']<5 and row['host_available_min_kib']>3*1024**2,'resource pressure')
    check(row['sample_peak'][0]<4096 and row['sample_peak'][1]<4096,'file limit')
    check(all(v['throttled_us']==0 for v in s.values()),'throttle')
    check(not any(row['queues'].values()),'drops')
    check(q['verified_close_resets']==0 and q['verified_bytes']==q['requests']*(q['size_bytes']+q.get('response_bytes',q['size_bytes'])),'client bytes')
    check(math.isclose(q['verified_bytes']*8000/q['elapsed_ns'], q['actual_mbit_s'], rel_tol=1e-10),'rate')
    check(sum(v['requests'] for v in q['routes'].values())==q['requests'],'request count')
    return [q['actual_mbit_s'],s['node']['cpu_ms']/1000,s['node']['peak_bytes']/2**20,q['latency']['total']['p99_us']/1000,s['proxy']['cpu_ms']/1000,s['proxy']['peak_bytes']/2**20,s['xray']['cpu_ms']/1000,s['xray']['peak_bytes']/2**20]
def verify(data):
    check(len(data)==4,'two runs required')
    check(''.join(v['kind'] for v in data)=='CSSC','order')
    for i in [0,2]:
        c,s=sorted(data[i:i+2],key=lambda v:v['kind'])
        check([c['core'],s['core']]==([5,6] if i==0 else [6,5]),'core swap')
        check(abs(c['start']-s['start'])<150_000_000,'start skew')
        for k in ('verified_bytes','size_bytes','requests','connections'):
            check(c['load'][k]==s['load'][k],'work divergence')
        for k in ('xray_gc','slack_ns'):
            check(c[k]==s[k],k)
        x=groups(c);y=groups(s)
        pct=[(b/a-1)*100 for a,b in zip(x,y)]
        ok=abs(pct[0])<=0.5 and y[1]<=x[1]*.8 and y[2]<=x[2]*.8 and y[3]<=x[3]
        yield i//2+1,ok,x,y,pct
if __name__=="__main__":
    for line in (root/'SHA256SUMS').read_text('utf8').splitlines():
        sha,path=line.split('  ',1)
        check(hashlib.sha256((root/path).read_bytes()).hexdigest()==sha,path)
    for f in sorted((root/'evidence').glob('*.json')):
        for i,ok,a,b,pct in verify(json.loads(f.read_bytes())):
            print(f.stem,i,'OK' if ok else 'MISS','Mbit/s Δ%% %.3f CPU Δ%% %.3f peak Δ%% %.3f p99 Δ%% %.3f'%tuple(pct[:4]))
