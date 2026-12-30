"""Recalculate the score and regenerate the GitHub chart from the paired CSV."""
from pathlib import Path
import csv,sys,math
root=Path(__file__).resolve().parent
S='ca6ea2afde1cbbe09000b8bfbe38850b74a43e197561e01dfc49b352af040031'
rows=list(csv.DictReader((root/'results.csv').read_text('utf-8-sig').splitlines()))
def pair(r,k):
 return float(r['S_'+k]),float(r['reference_'+k])
def change(r,k):
 a,b=pair(r,k)
 assert min(a,b)>0 and math.isfinite(a+b)
 d=100*(a/b-1)
 assert abs(d-float(r['delta_pct_'+k]))<.00001
 return d
def score(r):
 return (abs(change(r,'Mbit_s'))<.5 and change(r,'CPU_s')<=-20
         and change(r,'peak_MiB')<=-20 and change(r,'p99_ms')<=0)
def pick(name,t='0'):
 return sorted((r for r in rows if r['reference']==name and r['tun']==t),key=lambda r:(-int(r['KiB']),r['source'],r['order']))
assert __debug__ and len(rows)==24
for r in rows:
 assert r['sha256']==S and r['rate']=='80' and r['KiB'] in ('16','128')
 assert score(r)==(r['meets_target']=='1')
 assert r['order'] in ('S'+r['reference'],r['reference']+'S')
for k,t,n,m in [('N','0',8,8),('C','0',4,4),('N','3',8,6),('C','3',4,4)]:
 group=pick(k,t)
 assert len(group)==len(set((r['KiB'],r['source'],r['order'])for r in group))==n
 assert sum(map(score,group))==m
 print(f'{k}  Tun={t}  {m}/{n} pass')
def span(group,k):
 d=[-change(r,k) for r in group]
 return min(d),max(d)
def fmt(r,k):
 a,b=pair(r,k)
 return f'{a:.3f} / {b:.3f}'
def tag(r):
 return ('Repeat' if 'replay'in r['source'] else 'Main')+' · '+r['KiB']+' · '+r['order']
def table(group,ks):
 return '\n'.join('| '+tag(r)+' | '+' | '.join(fmt(r,k) for k in ks)+' |' for r in group)
def chart():
 out=['<svg xmlns="http://www.w3.org/2000/svg" width="1040" height="540" viewBox="0 0 1040 540" role="img" aria-labelledby="title desc">',
 '<title id="title">Caddy SE with stock Xray, reductions by reference</title><desc id="desc">The dots show each measured pair. CPU and memory savings exceeded 20 percent in all standard pairs. Overall p99 was lower in every pair.</desc>',
 '<rect width="1040" height="540" rx="20" fill="#101d2c"/>','<g font-family="system-ui, sans-serif">']
 def text(x,y,s,size=16,fill='#ecf4ff',weight=500):
  out.append(f'<text x="{x}" y="{y}" font-size="{size}" font-weight="{weight}" fill="{fill}">{s}</text>')
 text(38,43,'CADDY SE    /    ca6ea2af     +     XRAY 26.7.28',15,'#8bd6ef',700)
 text(38,86,'Savings across paired runs',32,'#ffffff',720)
 text(38,118,'384 tunnels   ·   1 vCPU per server group   ·   16 and 128 KiB   ·   standard gRPC framing',17,'#afc2d5')
 x0=264
 for tick in range(0,61,10):
  x=x0+tick*8.15
  out.append(f'<path d="M{x} 164 V454" stroke="#30455b" stroke-dasharray="3,5"/>')
  text(x-8,157,f'{tick}%',13,'#a5bacd')
 text(823,157,'MIN — MAX',13,'#a5bacd',650)
 for i,(metric,title) in enumerate([('CPU_s','CPU time'),('peak_MiB','Peak memory'),('p99_ms','Overall p99')]):
  y=194+100*i
  for key,color,label,off in [('N','#58e0cb','nginx',0),('C','#f9be71','Caddy + L4',36)]:
   if not off:text(37,y+21,title,17,'#f4f8fc',650)
   g=pick(key)
   lo,hi=span(g,metric)
   yy=y+off
   text(155,yy+5,label,15,color,650)
   out.append(f'<path d="M{x0+lo*8.15} {yy} H{x0+hi*8.15}" stroke="{color}" stroke-width="4" opacity="0.74"/>')
   for j,r in enumerate(g):
    out.append(f'<circle cx="{x0-change(r,metric)*8.15:.2f}" cy="{yy+[-4,3,0,6,-6,1,-1,4][j]}" r="4.3" stroke="#101d2c" fill="{color}"><title>{tag(r)} · {-change(r,metric):.2f}%</title></circle>')
   text(823,yy+5,f'{lo:.2f} – {hi:.2f}%',17,color,650)
 out.append(f'<path d="M{x0+163} 167 V354" stroke="#e6ecf2" stroke-width="1.25" stroke-dasharray="5,4"/>')
 text(38,488,'Dots represent individual pairs. The dashed line marks the 20% CPU and memory target.',15,'#bfcede')
 text(38,515,'Peak memory includes the proxy and server Xray. Larger reductions are better.',15,'#bfcede')
 return '\n'.join(out+['</g></svg>',''])
def make():
 h=['# Every paired run','','Numbers in each cell are Caddy SE / reference. The order assigns CPU 5 then CPU 6 in simultaneous runs. S is SE, N is nginx and C is the reference Caddy with L4. Sizes are KiB per direction. Main and Repeat use the same workload specification. The repeat uses the portable runner.','']
 p=['# Protocol p99 in milliseconds','','Each cell shows Caddy SE / reference. The four percentiles are separate distributions. They cannot be averaged to obtain the aggregate p99. The acceptance check uses the aggregate.','']
 for a,t,title in [('N','0','nginx'),('C','0','Caddy with L4'),('N','3','nginx · optional Tun 3'),('C','3','Caddy with L4 · optional Tun 3')]:
  data=pick(a,t)
  title='## '+title+f' · {sum(map(score,data))}/{len(data)} passed'
  h.extend([title,'','| Series · KiB · order | Useful Mbit/s | CPU seconds | Peak MiB | Overall p99 ms | Pass |','|---|---:|---:|---:|---:|:---:|'])
  for r in data:h.append(table([r],['Mbit_s','CPU_s','peak_MiB','p99_ms'])+(' Yes |' if score(r)else' No |'))
  h.append('')
  p.extend([title,'','| Series · KiB · order | Vision | Trojan | gRPC | XHTTP |','|---|---:|---:|---:|---:|',table(data,['vision_ms','trojan_ms','grpc_ms','xhttp_ms']),''])
 return {'savings.svg':chart(),'pairs.md':'\n'.join(h),'protocols.md':'\n'.join(p)}
if __name__=='__main__':
 assert sys.argv[1:] in ([],['--write'])
 for k,v in make().items():
  p=root/k
  if sys.argv[1:]:p.write_text(v,encoding='utf-8',newline='\n')
  assert p.read_text('utf-8')==v,k
 print('Checked 24 pairs, both tables and the chart.')
