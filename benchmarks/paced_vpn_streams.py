"""Bounded persistent-stream diagnostic for an isolated SOCKS test client."""
import concurrent.futures
import http.client
import math
import socket
import threading
import time


def _read(sock, length):
    data = bytearray()
    while len(data) < length:
        chunk = sock.recv(length - len(data))
        if not chunk:
            raise EOFError('short SOCKS reply')
        data.extend(chunk)
    return bytes(data)


def connect(socks, target):
    sock = socket.create_connection(('127.0.0.1', socks), timeout=2)
    try:
        sock.sendall(b'\x05\x01\x00')
        if _read(sock, 2) != b'\x05\x00':
            raise RuntimeError('SOCKS greeting rejected')
        sock.sendall(b'\x05\x01\x00\x01\x7f\x00\x00\x01' + target.to_bytes(2, 'big'))
        reply = _read(sock, 4)
        if reply[:3] != b'\x05\x00\x00':
            raise RuntimeError('SOCKS connect rejected')
        length = {1: 4, 4: 16}.get(reply[3])
        if reply[3] == 3:
            length = _read(sock, 1)[0]
        if length is None:
            raise RuntimeError('invalid SOCKS address type')
        _read(sock, length + 2)
        conn = http.client.HTTPConnection('stream.invalid', timeout=2)
        conn.sock = sock
        return conn
    except BaseException:
        sock.close()
        raise


def validate_inputs(socks, target, payload, flows, hz, seconds):
    if not (1 <= flows <= 160 and 1 <= hz <= 32 and 1 <= seconds <= 60 and 1 <= len(payload) <= 65536):
        raise ValueError('diagnostic bounds exceeded')
    endpoints = [socks] * flows if socks is None or isinstance(socks, int) else list(socks)
    if len(endpoints) != flows:
        raise ValueError('expected one SOCKS endpoint per flow')
    targets = [target] * flows if isinstance(target, int) else list(target)
    if len(targets) != flows:
        raise ValueError('expected one target per flow')
    return zip(endpoints, targets)


def summarize(per_flow, start, seconds, hz, payload, before, after, samples):
    flows = len(per_flow)
    # Each recorded delay is relative to its scheduled send slot. The latest
    # completion excludes sampling, socket audits and trace serialization.
    elapsed = max(
        (sequence + index / flows) / hz + delay / 1000
        for index, flow in enumerate(per_flow)
        for sequence, (delay, _) in enumerate(flow)
    )
    delays = sorted(a for flow in per_flow for a, _ in flow)
    lag = max(b for flow in per_flow for _, b in flow)
    if lag > 100 or elapsed > seconds + .5:
        raise RuntimeError(f'pacing missed: max start lag {lag:.2f} ms, elapsed {elapsed:.2f}s')
    flow_details = [
        {'flow_index': i, 'delivered_bytes': len(values) * len(payload),
         'scheduled_delays_ms': [delay for delay, _ in values],
         'start_lags_ms': [lag for _, lag in values]}
        for i, values in enumerate(per_flow)
    ]
    result = {'flows': flows, 'requests_per_flow': hz * seconds, 'seconds': seconds,
            'schedule_start_monotonic_s': start,
            'schedule_end_monotonic_s': start + seconds,
            'last_reply_elapsed_s': elapsed,
            'flow_details': flow_details,
            'delivered_bytes': len(delays) * len(payload), 'max_start_lag_ms': lag,
            'p95_scheduled_ms': delays[math.ceil(.95*len(delays))-1],
            'p99_scheduled_ms': delays[math.ceil(.99*len(delays))-1],
            'scheduled_delays_ms': delays, 'before': before, 'after': after,
            'samples': samples}
    return result


def measure(socks, target, payload, sample, guard, *, flows=8, hz=8, seconds=8,
            tls_context=None, synchronize=None, snapshot=None):
    """Measure persistent requests, optionally sharing a start time after warmup."""
    inputs = validate_inputs(socks, target, payload, flows, hz, seconds)
    clients = []
    stop = threading.Event()
    try:
        for endpoint, destination in inputs:
            port, tls_name = (destination, None) if isinstance(destination, int) else destination
            if endpoint is None:
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
                conn.connect()
            else:
                conn = connect(endpoint, port)
            clients.append(conn)
            if tls_name:
                if tls_context is None:
                    raise ValueError('inner TLS requires a verification context')
                conn.sock = tls_context.wrap_socket(conn.sock, server_hostname=tls_name)

        def request(conn):
            fd = conn.sock
            conn.request('GET', '/stream')
            reply = conn.getresponse()
            if reply.status != 200 or reply.read() != payload or conn.sock is not fd:
                raise RuntimeError('invalid payload or persistent connection replaced')

        for i, conn in enumerate(clients):
            try:
                request(conn)
            except Exception as exc:
                raise RuntimeError(f'warmup failed for flow {i}') from exc
        before_connections = snapshot() if snapshot is not None else None
        guard()
        before = sample()
        start = time.monotonic() + .10 if synchronize is None else synchronize()

        def flow(i, conn):
            values = []
            for n in range(hz * seconds):
                due = start + (n + i / flows) / hz
                if stop.wait(max(0, due - time.monotonic())):
                    raise RuntimeError('window stopped')
                sent = time.monotonic()
                request(conn)
                values.append(((time.monotonic() - due) * 1000, (sent - due) * 1000))
            return values

        samples = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=flows) as pool:
            futures = [pool.submit(flow, i, conn) for i, conn in enumerate(clients)]
            try:
                while not all(f.done() for f in futures):
                    guard()
                    samples.append(sample())
                    time.sleep(.25)
                per_flow = [f.result() for f in futures]
            finally:
                stop.set()
        after = sample()
        result = summarize(per_flow, start, seconds, hz, payload, before, after, samples)
        if snapshot is not None:
            result['connection_snapshots'] = {'before': before_connections, 'after': snapshot()}
        return result
    finally:
        for conn in clients:
            conn.close()
