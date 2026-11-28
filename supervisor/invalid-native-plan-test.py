"""Reject malformed BDFR3 plans and MPTCP before backend startup (Linux/root)."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--router', type=Path, required=True)
p.add_argument('--output', type=Path, required=True)
a = p.parse_args()
assert os.geteuid() == 0
a.output.mkdir(exist_ok=False)
a.output.chmod(0o755)
cases = [
    ('unknown-kind', 'BDFR3 {pid} 3000000000 1', 'X\t31111\tclient.example\n'),
    ('empty-port', 'BDFR3 {pid} 3000000000 1', 'T\t\tclient.example\t127.0.0.1\n'),
    ('zero-port', 'BDFR3 {pid} 3000000000 1', 'T\t0\tclient.example\t127.0.0.1\n'),
    ('overflow-port', 'BDFR3 {pid} 3000000000 1', 'T\t65536\tclient.example\t127.0.0.1\n'),
    ('empty-host', 'BDFR3 {pid} 3000000000 1', 'T\t31111\t\t127.0.0.1\n'),
    ('empty-target', 'BDFR3 {pid} 3000000000 1', 'T\t31111\tclient.example\t\n'),
    ('dns-target', 'BDFR3 {pid} 3000000000 1', 'T\t31111\tclient.example\tlocalhost\n'),
    ('remote-v4', 'BDFR3 {pid} 3000000000 1', 'T\t31111\tclient.example\t192.0.2.1\n'),
    ('remote-v6', 'BDFR3 {pid} 3000000000 1', 'T\t31111\tclient.example\t::2\n'),
    ('extra-handoff-target', 'BDFR3 {pid} 3000000000 1', 'H\t31111\tclient.example\t127.0.0.1\n'),
    ('extra-empty-field', 'BDFR3 {pid} 3000000000 1', 'H\t31111\tclient.example\t\n'),
    ('missing-newline', 'BDFR3 {pid} 3000000000 1', 'H\t31111\tclient.example'),
    ('invalid-log-level', 'BDFR3 {pid} 3000000000 4', 'H\t31111\tclient.example\n'),
    ('missing-log-level', 'BDFR3 {pid} 3000000000', 'H\t31111\tclient.example\n'),
    ('extra-header-field', 'BDFR3 {pid} 3000000000 1 extra', 'H\t31111\tclient.example\n'),
    ('mptcp-listener', 'BDFR3 {pid} 3000000000 1', 'H\t31111\tclient.example\n'),
]
rows = []
for name, header, route in cases:
    runtime = Path(tempfile.mkdtemp(prefix='bedolaga-vpn-invalid-'))
    runtime.chmod(0o700); os.chown(runtime, 10001, 10001)
    plan = runtime / 'front.routes'
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM, 262 if name == 'mptcp-listener' else 0)
    listener.bind(('127.0.0.1', 0)); listener.listen()
    def setup():
        os.setgroups([]); os.setgid(10001); os.setuid(10001)
        plan.write_text(header.format(pid=os.getpid()) + '\n' + route); plan.chmod(0o600)
    try:
        with (a.output / (name + '.log')).open('w') as log:
            result = subprocess.run([str(a.router.resolve()), str(listener.fileno()), str(plan), str(runtime),
                                     '31111', '/bin/false', 'unused', 'unused', 'unused'],
                                    pass_fds=(listener.fileno(),), preexec_fn=setup,
                                    stdout=log, stderr=log, timeout=5)
        assert result.returncode == 2, (name, result.returncode)
        assert list(runtime.iterdir()) == [plan]
        rows.append({'case': name, 'exit_code': 2, 'passed': True})
    finally:
        listener.close(); plan.unlink(missing_ok=True); runtime.rmdir()
(a.output / 'results.json').write_text(json.dumps(rows, indent=2))
print(json.dumps({'complete': True, 'cases': len(rows), 'performance_qualified': False}))
