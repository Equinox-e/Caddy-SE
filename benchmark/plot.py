#!/usr/bin/env python3
"""Render a Markdown table and PNG charts from published or local HTTP results."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter


INK = '#182638'
MUTED = '#55687c'
ACCENT = '#006f72'
NGINX = '#a24725'
GRID = '#dce5eb'


def read_rows(data):
    if 'rows' in data:
        return data['rows']
    if len(data['windows']) % 4:
        raise ValueError('Every profile needs four complete windows')
    rows = []
    for offset in range(0, len(data['windows']), 4):
        group = data['windows'][offset:offset+4]
        if [w['proxy'] for w in group] != ['nginx','caddy-se','caddy-se','nginx']:
            raise ValueError('Expected both execution orders')
        if len({(w['rate'],w['response_bytes']) for w in group}) != 1:
            raise ValueError('Profile and response size must match')
        for order,(caddy,nginx) in enumerate(((group[1],group[0]),(group[2],group[3])),1):
            def metrics(window):
                return dict(http_actual_rps=window['requests_per_second'],
                    http_body_mib_s=window['requests_per_second']*window['response_bytes']/2**20,
                    cpu_seconds=window['cpu_seconds'],peak_cgroup_mib=window['peak_memory_mib'],
                    http_p99_ms=window['scheduled_p99_ms'])
            c, n = metrics(caddy), metrics(nginx)
            comparable = min(c['http_actual_rps'],n['http_actual_rps']) >= .99*caddy['rate'] and abs(c['http_body_mib_s']/n['http_body_mib_s']-1)<=.005
            passed = (comparable and c['cpu_seconds']<=.8*n['cpu_seconds'] and c['peak_cgroup_mib']<=.8*n['peak_cgroup_mib'] and
                      c['http_p99_ms']<=n['http_p99_ms'] and not (caddy['throttled_usec'] or nginx['throttled_usec']))
            rows.append(dict(series='local',requests_per_second=caddy['rate'],response_bytes=caddy['response_bytes'],
                        order=order,caddy_se=c,nginx=n,passed=passed))
    return rows


def label(row):
    return f'{row["requests_per_second"]:,} r/s  /  order {row["order"]}' + ('  (repeat)' if row['series']=='holdout' else '')


def style(axis):
    for spine in axis.spines.values():
        spine.set_visible(False)
    axis.tick_params(length=0, colors=MUTED, labelsize=9)
    axis.grid(axis='x', color=GRID, linewidth=.7)
    axis.set_axisbelow(True)


def render(rows, directory, title):
    plt.rcParams.update({'font.family':'DejaVu Sans','text.color':INK,'axes.labelcolor':MUTED,'savefig.facecolor':'white'})
    labels=[label(row) for row in rows]
    y=list(range(len(rows)))
    fig, axes=plt.subplots(1,2,sharey=True,figsize=(11,4.4))
    fig.subplots_adjust(left=.245,right=.975,top=.78,bottom=.17,wspace=.17)
    fig.text(.025,.93,title,fontsize=20,weight='bold')
    fig.text(.025,.85,'CPU and peak cgroup memory as a share of nginx  ·  lower is better',color=MUTED,fontsize=10)
    for axis,field,name in zip(axes,('cpu_seconds','peak_cgroup_mib'),('CPU time','Peak memory'),strict=True):
        ratios=[row['caddy_se'][field]/row['nginx'][field] for row in rows]
        axis.barh(y,ratios,color=ACCENT,height=.53)
        for pos,ratio in zip(y,ratios,strict=True):
            inside=ratio>=.18
            axis.text(ratio+(-.018 if inside else .02),pos,f'{ratio:.0%}',va='center',
                      ha='right' if inside else 'left',fontsize=9,weight='bold',color='white' if inside else INK)
        axis.axvline(1,color=MUTED,linestyle='--',linewidth=1)
        axis.axvline(.8,color=NGINX,linestyle=':',linewidth=1.25)
        axis.set_xlim(0,max(1.13,max(ratios)+.17))
        axis.set_title(name,loc='left',fontsize=12,weight='bold')
        axis.xaxis.set_major_formatter(PercentFormatter(1,decimals=0))
        style(axis)
    axes[0].set_yticks(y,labels)
    axes[0].invert_yaxis()
    fig.text(.245,.06,'Dotted line  20% reduction target      Dashed line  nginx reference',fontsize=9,color=MUTED)
    fig.savefig(directory/'resources.png',dpi=165)
    plt.close(fig)

    fig,ax=plt.subplots(figsize=(11,4.1))
    fig.subplots_adjust(left=.245,right=.975,top=.76,bottom=.16)
    fig.text(.025,.93,'p99 response latency',fontsize=20,weight='bold')
    fig.text(.025,.85,'Measured from scheduled start  ·  milliseconds  ·  logarithmic scale',fontsize=10,color=MUTED)
    caddy=[row['caddy_se']['http_p99_ms'] for row in rows]
    nginx=[row['nginx']['http_p99_ms'] for row in rows]
    for pos,(a,b) in enumerate(zip(caddy,nginx,strict=True)):
        ax.hlines(pos,min(a,b),max(a,b),color=GRID,linewidth=2.2)
    ax.scatter(caddy,y,color=ACCENT,label='Caddy SE',s=48,zorder=3)
    ax.scatter(nginx,y,color=NGINX,label='nginx',s=48,zorder=3,marker='D')
    ax.set_xscale('log')
    ax.set_yticks(y,labels)
    ax.invert_yaxis()
    style(ax)
    ax.legend(loc='upper right',frameon=False,ncol=2,fontsize=9)
    fig.savefig(directory/'latency.png',dpi=165)
    plt.close(fig)


def markdown(rows):
    lines=['| Series | Requests/s | Response | Order | MiB/s | CPU seconds | Peak MiB | p99 ms | Gate |',
           '|---|---:|---:|---:|---:|---:|---:|---:|---|']
    for row in rows:
        values=[f'{row["caddy_se"][key]:.{digits}f} / {row["nginx"][key]:.{digits}f}' for key,digits in
                (('http_body_mib_s',6),('cpu_seconds',3),('peak_cgroup_mib',2),('http_p99_ms',3))]
        lines.append('| '+' | '.join([row['series'],f'{row["requests_per_second"]:,}',f'{row["response_bytes"]//1024} KiB',
                     str(row['order']),*values,'pass' if row['passed'] else 'outside target'])+' |')
    return '\n'.join(lines)+'\n'


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('results',type=Path)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    data=json.loads(args.results.read_text())
    rows=read_rows(data)
    if not rows:
        parser.error('no complete benchmark pairs')
    args.output.mkdir(parents=True,exist_ok=True)
    render(rows,args.output,'Caddy SE R1811 vs nginx' if 'revision' in data else 'Local Caddy SE vs nginx')
    (args.output/'table.md').write_text(markdown(rows),encoding='utf-8')


if __name__=='__main__':
    main()
