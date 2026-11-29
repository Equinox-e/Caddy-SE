#!/usr/bin/env python3
"""Create paired HTTP/2 and VLESS/gRPC figures and tables from benchmark JSON."""

import argparse
import json
from pathlib import Path

from plot import ACCENT, GRID, INK, MUTED, NGINX, plt, style
from matplotlib.ticker import PercentFormatter

CASES = (
    ('http2', 'HTTP/2', 'Initial'),
    ('http2-repeat', 'HTTP/2', 'Repeat'),
    ('grpc', 'VLESS/gRPC', 'Initial'),
)


def pairs(data, series):
    order = data['proxy_order']
    if order not in (['caddy-se','nginx','nginx','caddy-se'], ['nginx','caddy-se','caddy-se','nginx']):
        raise ValueError('Expected both proxy starting orders')
    windows = data['windows']
    if not windows or len(windows) % 4:
        raise ValueError('Expected four windows per profile')
    for start in range(0,len(windows),4):
        group=windows[start:start+4]
        if [w['proxy'] for w in group]!=order or len({(w['rate'],w['response_bytes']) for w in group})!=1:
            raise ValueError('Mismatched paired windows')
        for a,b in (group[:2],group[2:]):
            c,n=sorted((a,b),key=lambda w:w['proxy'])
            first='Caddy SE' if a['proxy']=='caddy-se' else 'nginx'
            rate=c['rate']
            traffic_ok=(min(w['requests_per_second'] for w in (c,n))>=.99*rate and
                        abs(c['delivered_mib_s']/n['delivered_mib_s']-1)<=.005)
            healthy=not any(w.get(k,0) for w in (c,n) for k in ('errors','payload_errors','protocol_errors',
                'body_errors','status_errors','fetch_errors','throttled_usec'))
            cpu=c['cpu_seconds']/n['cpu_seconds']
            peak=c['peak_memory_mib']/n['peak_memory_mib']
            gate=traffic_ok and healthy and max(cpu,peak)<=.8 and c['scheduled_p99_ms']<=n['scheduled_p99_ms']
            yield dict(rate=rate,first=first,series=series,caddy=c,nginx=n,cpu=cpu,peak=peak,passed=gate)


def render(rows, title, rate_unit, target):
    plt.rcParams.update({'font.family':'DejaVu Sans','text.color':INK,'axes.labelcolor':MUTED,
                         'savefig.facecolor':'white'})
    height=.49*len(rows)+2.25
    fig,axes=plt.subplots(1,3,sharey=True,figsize=(12.8,height),gridspec_kw={'width_ratios':[1,1,1.3]})
    fig.subplots_adjust(left=.22,right=.96,top=1-1.15/height,bottom=.64/height,wspace=.22)
    fig.text(.025,1-.32/height,f'{title} against nginx',fontsize=21,weight='bold')
    fig.text(.025,1-.65/height,'512 KiB responses · one row per paired comparison',fontsize=10,color=MUTED)
    labels=[f"{r['rate']} {rate_unit}  |  {r['series']}  |  {r['first']} first" for r in rows]
    y=list(range(len(rows)))
    for ax,key,label in zip(axes[:2],('cpu','peak'),('CPU time','Peak cgroup memory'),strict=True):
        values=[r[key] for r in rows]
        ax.barh(y,values,color=ACCENT,height=.56)
        ax.set_xlim(0,max(1.08,max(values)*1.08))
        ax.axvline(.8,color=NGINX,linestyle=':',linewidth=1.25)
        ax.axvline(1,color=MUTED,linestyle='--',linewidth=1)
        ax.xaxis.set_major_formatter(PercentFormatter(1,decimals=0))
        ax.set_title(label,loc='left',fontsize=11,weight='bold')
        for i,value in enumerate(values):
            ax.text(value-.017 if value>.18 else value+.01,i,f'{value:.0%}',va='center',
                    ha='right' if value>.18 else 'left',color='white' if value>.18 else INK,
                    fontsize=9,weight='bold')
        style(ax)
    ax=axes[2]
    caddy=[r['caddy']['scheduled_p99_ms'] for r in rows]
    nginx=[r['nginx']['scheduled_p99_ms'] for r in rows]
    for i,(c,n) in enumerate(zip(caddy,nginx,strict=True)):
        ax.hlines(i,min(c,n),max(c,n),color=GRID,linewidth=2)
    ax.scatter(caddy,y,color=ACCENT,s=43,label='Caddy SE',zorder=3)
    ax.scatter(nginx,y,color=NGINX,s=39,label='nginx',marker='D',zorder=3)
    ax.set_xscale('log')
    ax.set_title('p99 latency, ms (log scale)',loc='left',fontsize=11,weight='bold')
    style(ax)
    fig.legend(*ax.get_legend_handles_labels(),frameon=False,loc='upper right',
               bbox_to_anchor=(.963,1-.30/height),ncol=2,fontsize=9)
    axes[0].set_yticks(y,labels)
    axes[0].set_ylim(len(rows)-.48,-.52)
    for axis in axes[1:]:
        axis.tick_params(labelleft=False)
    fig.text(.026,.14/height,'Resource bars show Caddy SE as a share of nginx. Dotted line marks the 20% reduction target.',
             fontsize=8.8,color=MUTED)
    fig.savefig(target,dpi=160)
    plt.close(fig)


def table(rows):
    lines=['| Series | Rate | First | MiB/s | CPU seconds | Peak MiB | p99 ms | Result |',
           '|---|---:|---|---:|---:|---:|---:|---|']
    for r in rows:
        c,n=r['caddy'],r['nginx']
        values=[f'{c[k]:.3f} / {n[k]:.3f}' for k in
                ('delivered_mib_s','cpu_seconds','peak_memory_mib','scheduled_p99_ms')]
        lines.append('| '+' | '.join([r['series'],str(r['rate']),r['first'],*values,
                                      'Pass' if r['passed'] else 'Outside target'])+' |')
    return lines


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results',type=Path,help='directory with HTTP/2 and/or gRPC result JSON')
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    sets={'HTTP/2':[],'VLESS/gRPC':[]}
    for name,title,series in CASES:
        path=args.results/f'{name}.json'
        if path.is_file():
            sets[title].extend(pairs(json.loads(path.read_bytes()),series))
    if not any(sets.values()):
        parser.error('no benchmark JSON files found')
    args.output.mkdir(parents=True,exist_ok=True)
    lines=['# Paired results','','Resource and delay columns show **Caddy SE / nginx**.','']
    for title,rows in sets.items():
        if rows:
            is_http=title=='HTTP/2'
            image='http2.png' if is_http else 'grpc.png'
            render(rows,title,'req/s' if is_http else 'exch/s',args.output/image)
            lines.extend([f'## {title}','',f'![{title} comparison]({image})','',*table(rows),''])
    (args.output/'table.md').write_text('\n'.join(lines).rstrip()+'\n',encoding='utf-8')


if __name__=='__main__':
    main()
