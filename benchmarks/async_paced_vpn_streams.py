"""Event-loop client for the same fixed-length persistent-stream diagnostic."""
import asyncio
import time

from paced_vpn_streams import connect, summarize, validate_inputs


async def open_client(endpoint, target, tls_context):
    port, tls_name = (target, None) if isinstance(target, int) else target
    if tls_name and tls_context is None:
        raise ValueError('inner TLS requires a verification context')
    if endpoint is None:
        reader, writer = await asyncio.open_connection('127.0.0.1', port, limit=8192)
    else:
        # Reuse the established SOCKS handshake outside the measured window.
        conn = connect(endpoint, port)
        sock = conn.sock
        conn.sock = None
        try:
            sock.setblocking(False)
            reader, writer = await asyncio.open_connection(sock=sock, limit=8192)
        except BaseException:
            sock.close()
            raise
    try:
        if tls_name:
            await writer.start_tls(tls_context, server_hostname=tls_name, ssl_handshake_timeout=2)
    except BaseException:
        writer.close()
        raise
    return reader, writer


async def request(reader, writer, payload):
    async with asyncio.timeout(2):
        writer.write(b'GET /stream HTTP/1.1\r\nHost: stream.invalid\r\nAccept-Encoding: identity\r\n\r\n')
        await writer.drain()
        head = await reader.readuntil(b'\r\n\r\n')
        status, *headers = head.split(b'\r\n')
        length = []
        for line in headers:
            name, _, value = line.partition(b':')
            if name.lower() == b'content-length':
                length.append(value.strip())
        if status.split()[:2] != [b'HTTP/1.1', b'200'] or length != [str(len(payload)).encode()]:
            raise RuntimeError('expected a fixed-length HTTP/1.1 200 response')
        if await reader.readexactly(len(payload)) != payload:
            raise RuntimeError('invalid payload')


async def run(inputs, payload, sample, guard, *, flows, hz, seconds,
              tls_context, synchronize, snapshot):
    clients = []
    try:
        for index, (endpoint, target) in enumerate(inputs):
            try:
                client = await open_client(endpoint, target, tls_context)
                clients.append(client)
                await request(*client, payload)
            except Exception as exc:
                raise RuntimeError(f'warmup failed for flow {index}') from exc
        before_connections = snapshot() if snapshot is not None else None
        guard()
        before = sample()
        start = time.monotonic() + .10 if synchronize is None else synchronize()

        async def flow(index, client):
            delays = []
            for sequence in range(hz * seconds):
                due = start + (sequence + index / flows) / hz
                await asyncio.sleep(max(0, due - time.monotonic()))
                sent = time.monotonic()
                await request(*client, payload)
                delays.append(((time.monotonic() - due) * 1000, (sent - due) * 1000))
            return delays

        def guarded_sample():
            guard()
            return sample()

        samples = []
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(flow(i, client)) for i, client in enumerate(clients)]
            while not all(task.done() for task in tasks):
                samples.append(await asyncio.to_thread(guarded_sample))
                await asyncio.sleep(.25)
        after = sample()
        result = summarize([task.result() for task in tasks], start, seconds, hz, payload, before, after, samples)
        if snapshot is not None:
            result['connection_snapshots'] = {'before': before_connections, 'after': snapshot()}
        return result
    finally:
        for _, writer in clients:
            writer.close()
        await asyncio.gather(*(writer.wait_closed() for _, writer in clients), return_exceptions=True)


def measure(socks, target, payload, sample, guard, *, flows=8, hz=8, seconds=8,
            tls_context=None, synchronize=None, snapshot=None):
    """Pace every connection in one event loop, with sampling on a worker thread."""
    inputs = validate_inputs(socks, target, payload, flows, hz, seconds)
    return asyncio.run(run(inputs, payload, sample, guard, flows=flows, hz=hz,
                           seconds=seconds, tls_context=tls_context,
                           synchronize=synchronize, snapshot=snapshot))
