import csv, json, math, html, io, statistics, sys
from pathlib import Path
from audit import verify

base=Path(__file__).resolve().parent
def table(path, data):
    text='\n'.join(data).rstrip()+'\n'
    if '--check' in sys.argv:
        if (base/path).read_text(encoding="utf-8") != text: raise ValueError(path)
    else:
        (base/path).write_text(text,encoding="utf-8",newline="\n")

rows=list(csv.DictReader((base/'results.csv').open(encoding='utf8')))
if len(rows)!=48:raise ValueError("Unexpected group size")
pairs=[]
per=[]
higher=[]
for f in sorted((base/'evidence').glob('*.json')):
    data=json.loads(f.read_text())
    for i,ok,a,b,pct in verify(data):
        if not ok: raise ValueError((f.stem,i))
        key=f.stem,i
        series=[r for r in rows if r['case']==key[0] and int(r['pass'])==key[1]]
        cs=sorted(series,key=lambda r:r['proxy'])
        assert [r['proxy'] for r in cs]==['C','S']
        for r,v in zip(cs,(a,b)):
            for field,value in zip(('mbit_s','group_cpu_s','group_peak_mib','p99_ms','proxy_cpu_s','proxy_peak_mib','xray_cpu_s','xray_peak_mib'),v):
                if abs(float(r[field])-value)>0.000002:raise ValueError((key,field))
        c,s=sorted(data[(i-1)*2:i*2],key=lambda q:q['kind'])
        for row,d in zip(cs,(c,s)):
            assert row['transport']==('unix' if d['unix'] else 'tcp')
            assert int(row['requests'])==d['load']['requests'] and int(row['tunnels'])==d['load']['connections']
        pairs.append((key,' → '.join(q['transport'].upper() for q in cs),a,b,[-n for n in pct]))
        for route in ['vision','trojan','grpc','xhttp']:
            v=[q['load']['routes'][route]['p99_us']/1000 for q in [c,s]]
            assert all(abs(n-float(r[route+'_p99_ms']))<1e-5 for r,n in zip(cs,v))
            change=(v[1]/v[0]-1)*100
            row=f'| {key[0]} | {i} | {route} | {v[0]:.3f} | {v[1]:.3f} | {change:+.2f}% |'
            per.append(row)
            if change>0:higher.append(row)
assert len(pairs)==24 and len(per)==96
header=['| Scenario | Pass | Protocol | Reference ms | SE ms | Change |','|---|---:|---|---:|---:|---:|']
lines=['# Paired results','', 'Each cell shows Caddy with L4 followed by Sandpiper. CPU and memory include the server Xray. Pass 2 exchanges the CPU assignments. [Method](README.md) · [Component data](results.csv) · [Protocol detail](protocols.md)','', '| Scenario | Pass | Hops | Mbit/s | CPU seconds | CPU saved | Peak MiB | Peak saved | p99 ms |','|---|---:|---|---:|---:|---:|---:|---:|---:|']
for (case,i),transport,a,b,p in pairs:
    lines.append(f'| {case} | {i} | {transport} | {a[0]:.3f} → {b[0]:.3f} | {a[1]:.3f} → {b[1]:.3f} | {p[1]:.2f}% | {a[2]:.2f} → {b[2]:.2f} | {p[2]:.2f}% | {a[3]:.2f} → {b[3]:.2f} |')
table('pairs.md',lines+['','## Where a protocol p99 increased','',f'{len(higher)} of {len(per)} individual comparisons. Increases are shown without a tolerance.','']+header+higher)
table('protocols.md',['# p99 by protocol','', 'Positive changes indicate longer latency. [All pairs](pairs.md)','']+header+per)
svg=['<svg xmlns="http://www.w3.org/2000/svg" width="1160" height="862" viewBox="0 0 1160 862" role="img" aria-labelledby="title description">',
     '<title id="title">Caddy SE Sandpiper compared with Caddy and Layer 4</title>',
     '<desc id="description">Percentage reductions in group CPU time, peak memory and aggregate p99. Rows show both passes for each scenario. See pairs.md for the full data.</desc>',
     '<rect width="1160" height="862" rx="18" fill="#101d2d"/>','<g font-family="Inter,DejaVu Sans,sans-serif">']
def label(x,y,msg,size=15,color='#dbeaff',weight=400,anchor='start'):
    svg.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" font-size="{size}" fill="{color}" font-weight="{weight}">{html.escape(msg)}</text>')
label(34,40,'CADDY SE   /   SANDPIPER     •     fe11d09d',15,'#68e0cf',700)
label(34,82,'One CPU per server group, two passes per workload',30,'white',700)
label(34,113,'Savings relative to Caddy with L4 and stock Xray. Each bar starts at zero. Larger reductions are better.',18)
label(34,158,'Scenario',16,'#a8c0d8',600)
for x,name,limit in zip((244,550,856),('CPU time','Peak memory','Overall p99'),(50,50,80)):
    label(x,158,name,18,'white',600)
    label(x+225,158,f'0–{limit}%',14,'#a8c0d8',400,'end')
for j in range(12):
    a,b=pairs[2*j:2*j+2]
    y=180+50*j
    svg.append(f'<path d="M34 {y-10}H1122" stroke="#283c54"/>')
    label(34,y+13,a[0][0],16,'white',600)
    label(34,y+31,a[1].replace('UNIX','Unix'),13,'#a8c0d8')
    for i,row in enumerate((a,b)):
        yy=y+i*19
        label(209,yy+11,str(i+1),13,'#a8c0d8')
        for x,value,scale in zip((244,550,856),row[4][1:4],(50,50,80)):
            color=('#68e0cf','#89b7ff')[i]
            svg.append(f'<rect x="{x}" y="{yy}" width="211" height="12" rx="3" fill="#23374d"/><rect x="{x}" y="{yy}" width="{211*value/scale:.2f}" height="12" rx="3" fill="{color}"/>')
            label(x+268,yy+11,f'{value:.1f}%',14,color,600,'end')
for x,msg,col in [(34,'Pass 1','#68e0cf'),(149,'Pass 2','#89b7ff')]:
    label(x,806,msg,16,col,600)
label(298,806,'The dotted lines mark 20% savings in CPU and memory.',16)
for x in (244,550):
    svg.append(f'<path d="M{x+84.4} 170V774" stroke="#ffffff" stroke-dasharray="3 4" stroke-opacity=".85"/>')
label(34,837,'Verified payload spread ≤ 0.22%. Eight of 96 protocol p99 comparisons were slower. See pairs.md for details.',15,'#a8c0d8')
svg.append('</g></svg>')
table('savings.svg',svg)
print(len(pairs),'pairs',len(higher),'protocol increases',sum(int(r['requests'])for r in rows),'exchanges')
for i,name in enumerate(('rate','cpu','peak','p99')):
    nums=[e[4][i] for e in pairs];print(name,round(min(nums),3),round(statistics.median(nums),3),round(max(nums),3))
