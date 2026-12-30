#!/usr/bin/env python3
"""Small, sequential local reproduction. Run only inside a dedicated lab unit."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess as sp
import sys
import tempfile
import time

# Only import the configuration template shipped next to this file.
here = Path(__file__).resolve().parent
sys.path.insert(0, str(here))
from generate import prepare


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def measure(group):
    cpu = dict(line.split() for line in (group / 'cpu.stat').read_text().splitlines())
    return int(cpu['usage_usec']), int(cpu.get('throttled_usec', 0)), int((group/'memory.peak').read_text())


def put(pid, group):
    (group / 'cgroup.procs').write_text(str(pid))


def delegate():
    path = Path('/sys/fs/cgroup') / Path('/proc/self/cgroup').read_text().strip().split('::/')[-1]
    require(path.name.startswith('se-lab-') and path.name.endswith('.service'), 'Use a fresh se-lab-*.service')
    require((path/'cgroup.procs').read_text().split() == [str(os.getpid())], 'The unit must run only this driver')
    require({'cpu', 'memory'} <= set((path/'cgroup.controllers').read_text().split()), 'Delegate cpu and memory')
    child = path / 'driver'
    child.mkdir()
    put(os.getpid(), child)
    (path/'cgroup.subtree_control').write_text('+cpu +memory')
    return path


def checksum(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def stop(p):
    if p.poll() is None:
        p.terminate()
        try:
            p.wait(timeout=5)
        except sp.TimeoutExpired:
            p.kill()
            p.wait()


def lane(args, tmp, kind, i, group, cpus):
    is_se = kind == 'S'
    server = 'server' if is_se and not args.tcp else 'serverT'
    front = args.se if is_se else args.reference
    group.mkdir()
    children = []
    with contextlib.ExitStack() as stack:
        def spawn(command, service=False, profile=False):
            env = dict(PATH='/usr/bin:/bin', HOME=str(tmp), SSL_CERT_FILE=str(tmp/'ec.pem'),
                       GOMAXPROCS='1', LANG='C', XDG_CONFIG_HOME=str(tmp), XDG_DATA_HOME=str(tmp))
            if profile:
                env.update(dict(line.split('=', 1) for line in (here/'test-profile.env').read_text().splitlines() if line))
            def before():
                if service:
                    put(os.getpid(), group)
                    os.sched_setaffinity(0, [cpus[0]])
                    if profile:
                        os.sched_setscheduler(0, os.SCHED_BATCH, os.sched_param(0))
            p = sp.Popen(command, env=env, cwd=tmp, preexec_fn=before, stdin=sp.DEVNULL,
                         stdout=sp.DEVNULL, stderr=sys.stderr)
            stack.callback(stop, p)
            children.append(p)
        spawn([sys.executable, '-I', '-B', here/'repeat32.py'])
        spawn([args.xray, 'run', '-config', tmp/(server+'.json')], service=True)
        spawn([front, 'run', '--config', tmp/(kind+'.json')], service=True, profile=is_se)
        spawn([args.xray, 'run', '-config', tmp/'client.json'])
        time.sleep(2)
        require(all(p.poll() is None for p in children), 'A test service exited before load')
        require(len((group/'cgroup.procs').read_text().split()) == 2, 'Server accounting mismatch')
        start = measure(group)
        before = time.monotonic()
        load = json.loads(sp.check_output([sys.executable, '-I', '-B', here/'many16.py',
                      '--rate', '64', '--seconds', '40', '--size', '640'], timeout=60, cwd=tmp,
                      env={'PATH':'/usr/bin:/bin', 'BURST':'10'}))
        elapsed = time.monotonic()-before
        end = measure(group)
        require(all(p.poll() is None for p in children), 'A test service exited during load')
        require(end[1] == start[1], 'CPU throttled')
        require(load['connections'] == 256 and load['requests'] == 2560 and
                load['verified_bytes'] == 2560*5760 and not load['verified_close_resets'], 'Incomplete data')
        result = dict(position=i, kind=kind, transport='unix' if server=='server' else 'tcp',
                      cpu_seconds=(end[0]-start[0])/1e6, peak_mib=end[2]/2**20,
                      mbit_s=load['actual_mbit_s'], p99_ms=load['latency']['total']['p99_us']/1000,
                      cpu=cpus[0], driver_seconds=elapsed, load=load)
    return result


def compare(c, s):
    require(c['kind']=='C' and s['kind']=='S', 'invalid pair')
    rate = s['mbit_s']/c['mbit_s'] - 1
    cpu = 1 - s['cpu_seconds']/c['cpu_seconds']
    ram = 1 - s['peak_mib']/c['peak_mib']
    lat = s['p99_ms']/c['p99_ms'] - 1
    return dict(throughput_change=rate, cpu_saved=cpu, peak_saved=ram,
                p99_change=lat, passed=(abs(s['mbit_s'] - c['mbit_s']) <= .005*c['mbit_s']
                    and s['cpu_seconds'] <= .8*c['cpu_seconds']
                    and s['peak_mib'] <= .8*c['peak_mib'] and lat<=0))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('reference', 'se', 'xray'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--tcp', action='store_true')
    parser.add_argument('--mode', choices=['stream-one','packet-up'], default='stream-one')
    args = parser.parse_args()
    require(__debug__ and sys.flags.isolated and os.geteuid()!=0, 'Use non-root python3 -I without -O')
    require({n for _,n in socket.if_nameindex()}=={'lo'}, 'PrivateNetwork required')
    require(not Path('/tmp/l4').exists() and not Path('/tmp/bench-access.log').exists(), 'Fresh private /tmp required')
    for name in ('reference','se','xray'):
        setattr(args,name,getattr(args,name).resolve(strict=True))
    cpus=sorted(os.sched_getaffinity(0))
    require(len(cpus)>=2, 'Need one server CPU and at least one driver CPU')
    os.umask(0o077)
    metadata={key:checksum(getattr(args,key)) for key in ('reference','se','xray')}
    print(json.dumps(dict(binaries=metadata, mode=args.mode)),flush=True)
    path=delegate()
    os.sched_setaffinity(0,cpus[1:])
    Path('/tmp/l4').mkdir(mode=0o700)
    rows=[]
    for i,kind in enumerate('CSSC',1):
        with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
            tmp=Path(tmp)
            # Put all setup messages on stderr, keeping stdout machine-readable.
            with contextlib.redirect_stdout(sys.stderr):
                prepare(tmp,args.xray,args.mode,args.tcp)
            row=lane(args,tmp,kind,i,path/('lane-'+str(i)),cpus)
            rows.append(row)
            print(json.dumps(row),flush=True)
            if i%2==0:
                print(json.dumps(compare(*sorted(rows[-2:],key=lambda r:r['kind']))),flush=True)


if __name__ == '__main__':
    main()
