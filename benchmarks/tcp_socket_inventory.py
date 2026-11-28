"""Snapshot established TCP sockets inside an isolated Linux benchmark."""

from pathlib import Path


def established_sockets(groups, owners):
    """Group server-side sockets by local port and report each observed FD owner."""
    group_by_port = {}
    for name, ports in groups.items():
        for port in ports:
            if port in group_by_port:
                raise ValueError(f'ambiguous listener port {port}')
            group_by_port[port] = name
    sockets = {name: [] for name in groups}
    verified = {}
    for family, filename in ((4, 'tcp'), (6, 'tcp6')):
        table = Path('/proc/net') / filename
        if not table.exists() and family == 6:
            continue
        for line in table.read_text().splitlines()[1:]:
            fields = line.split()
            local_port = int(fields[1].split(':')[1], 16)
            if fields[3] != '01' or local_port not in group_by_port:
                continue
            inode = int(fields[9])
            # Count an established socket only once per snapshot.
            if inode in verified:
                continue
            item = {'family': family, 'local_port': local_port,
                    'remote_port': int(fields[2].split(':')[1], 16),
                    'inode': inode, 'owners': []}
            sockets[group_by_port[local_port]].append(item)
            if inode:
                verified[inode] = item
    for role, pid in sorted(owners.items()):
        for descriptor in (Path('/proc') / str(pid) / 'fd').iterdir():
            try:
                target = str(descriptor.readlink())
            except FileNotFoundError:
                continue
            if target.startswith('socket:[') and target.endswith(']'):
                item = verified.get(int(target[8:-1]))
                if item is not None and role not in item['owners']:
                    item['owners'].append(role)
    return sockets
