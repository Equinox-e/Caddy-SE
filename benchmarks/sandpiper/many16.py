
import argparse
import asyncio
import json
from math import ceil
import socket
import struct
from time import monotonic_ns

SOCKS_LISTENER = ("127.0.0.1", 7680)
ECHO_TARGET = ("127.0.0.1", 7675)


def percentile(values, percentile):
    return round(sorted(values)[ceil(len(values) * percentile) - 1] / 1000, 3)


import os
reuse=int(os.environ['BURST'])
assert reuse in (1,10)
slots={}
locks={}
fresh=[]
connected_count=0
async def echo_once(index,*args):
    try:
        return await exchange(index,*args)
    except Exception as e:
        raise RuntimeError(f"transport {('xhttp','grpc','vision','trojan')[index%4]} request {index} ordinal {(index//256)%reuse} failed {e}") from e
async def exchange(index, deadline_ns, body_suffix, http_header):
    global connected_count
    slot=index%256
    started=monotonic_ns()
    body=struct.pack("!Q", index)+body_suffix
    async with asyncio.timeout(5),locks.setdefault(slot,asyncio.Lock()):
        ordinal=(index//256)%reuse
        last=ordinal==reuse-1
        if not ordinal:
            assert slot not in slots
            reader,writer=await asyncio.open_connection(SOCKS_LISTENER[0],(7680+index%4 if index%4>1 or (slot//4)%16==0 else 7684+2*((slot//4)%16-1)+index%4))
            slots[slot]=(reader,writer)
            connected_count+=1
            writer.write(b"\x05\x01\x00")
            await writer.drain()
            if await reader.readexactly(2) != b"\x05\x00":
                raise RuntimeError("laboratory SOCKS5 authentication failed")
            writer.write(b"\x05\x01\x00\x01" + socket.inet_aton(ECHO_TARGET[0]) + struct.pack("!H", ECHO_TARGET[1]))
            await writer.drain()
            status = await reader.readexactly(4)
            if status[:3] != b"\x05\x00\x00":
                raise RuntimeError(f"laboratory SOCKS5 connect failed with reply {status.hex()}")
            match status[3]:
                case 1:
                    await reader.readexactly(4)
                case 3:
                    length, = await reader.readexactly(1)
                    await reader.readexactly(length)
                case 4:
                    await reader.readexactly(16)
                case address_type:
                    raise RuntimeError(f"unexpected SOCKS5 address type {address_type}")
            await reader.readexactly(2)
        else:
            reader,writer=slots[slot]
        connected=monotonic_ns()
        try:
            if not last:
                http_header=http_header.replace(b'Connection: close',b'Connection: keep-alive')
            writer.write(http_header.replace(b'POST /verify HTTP/1.1\r\n',b'POST /verify HTTP/1.1\r\nExpect: 100-continue\r\n'))
            await writer.drain()
            if await reader.readuntil(b'\r\n\r\n') != b'HTTP/1.1 100 Continue\r\n\r\n':
                raise RuntimeError("expected HTTP 100")
            ack=monotonic_ns()
            writer.write(body)
            await writer.drain()
            head = await reader.readuntil(b"\r\n\r\n")
            received_head = monotonic_ns()
            status, *fields = head[:-4].split(b"\r\n")
            if status.split(b" ", 2)[1] != b"200":
                raise RuntimeError(f"echo returned {status!r}")
            lengths = [int(value) for name, value in (field.split(b":", 1) for field in fields)
                       if name.lower() == b"content-length"]
            if lengths != [len(body)*8]:
                raise RuntimeError("unexpected echo length")
            response = await reader.readexactly(len(body)*8)
            if response != body*8:
                raise RuntimeError(f"echo changed body for request {index}")
            assert (b'X-Ordinal: '+str(ordinal).encode()) in fields
            completed = monotonic_ns()
            fresh.append((index,ordinal,ack-connected,completed-ack,completed-started))
            return (started-deadline_ns,connected-started,received_head-connected,completed-received_head,completed-started,completed,0)
        finally:
            if last:
                slots.pop(slot)
                writer.close()
                await writer.wait_closed()

async def probe(rate, seconds, size, maximum_inflight):
    if rate < 1 or seconds < 1 or not 8 <= size <= 1 << 20 or maximum_inflight < 1:
        raise ValueError("invalid laboratory workload")
    workload = rate * seconds
    body_suffix = (bytes(range(256)) * ceil((size - 8) / 256))[:size - 8]
    http_header = (b"POST /verify HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nContent-Length: "
                   + str(size).encode("ascii") + b"\r\n\r\n")
    running = set()
    observed = []
    peak_inflight = 0

    start = monotonic_ns()
    async with asyncio.TaskGroup() as group:
        for index in range(workload):
            deadline_ns = start + index * 1_000_000_000 // rate
            until = deadline_ns - monotonic_ns()
            if until > 0:
                await asyncio.sleep(until / 1e9)
            # An overloaded generator must surface failures instead of
            # reducing request rate by blocking on a full semaphore.
            if len(running) >= maximum_inflight:
                raise RuntimeError(f"inflight limit reached at request {index}")
            task = group.create_task(echo_once(index, deadline_ns, body_suffix, http_header))
            running.add(task)
            observed.append(task)
            task.add_done_callback(running.discard)
            peak_inflight = max(peak_inflight, len(running))
    observations = [task.result() for task in observed]
    assert len(observations) == workload
    samples = list(zip(*observations, strict=True))
    elapsed = max(samples[-2]) - start
    metrics = {}
    for name, elapsed_times in zip(("start_lag", "socks_connect", "request_to_headers", "response_body", "total"),
                                   samples[:-2], strict=True):
        metrics[name] = dict(p50_us=percentile(elapsed_times, .5), p99_us=percentile(elapsed_times, .99))
    verified = workload * size * 9
    per_route = {tag:dict(requests=len(observations[i::4]),p99_us=percentile(samples[4][i::4],.99)) for i,tag in enumerate(('xhttp','grpc','vision','trojan'))}
    assert not slots and len(fresh)==workload and connected_count*reuse==workload
    phases={}
    for name,pred in [('first',lambda o:o==0),('reused',lambda o:o>0)]:
        subset=[x for x in fresh if pred(x[1])]
        if subset:
            phases[name]={k:[percentile([v[col] for v in subset],p) for p in (.5,.99)] for k,col in [('to100',2),('payload',3),('total',4)]}
    times=sorted(fresh)
    assert all(v[0]==i for i,v in enumerate(times))
    windows=[]
    for i in range(0,len(times),96):
        w=times[i:i+96]
        ms=[v[4]/1e6 for v in w]
        windows.append([i,w[0][1],round(sum(ms)/len(ms),3),round(max(ms),3),sum(t>=20 for t in ms),sum(t>=50 for t in ms),sum(t>=100 for t in ms),round(max(v[2] for v in w)/1e6,3),round(max(v[3] for v in w)/1e6,3)])
    return dict(windows=windows,connections=connected_count,phases_us=phases,routes=per_route,requests=workload, verified_bytes=verified, actual_mbit_s=verified * 8000 / elapsed,
                elapsed_ns=elapsed, size_bytes=size, response_bytes=8*size, maximum_inflight=peak_inflight, verified_close_resets=sum(samples[-1]), latency=metrics)


def main():
    parser = argparse.ArgumentParser(description="Verify stock Xray XHTTP on an isolated SOCKS5 echo path.")
    parser.add_argument("--rate", type=int, required=True)
    parser.add_argument("--seconds", type=int, required=True)
    parser.add_argument("--size", type=int, required=True)
    parser.add_argument("--inflight", type=int, default=128)
    workload = parser.parse_args()
    print(json.dumps(asyncio.run(probe(workload.rate, workload.seconds, workload.size, workload.inflight))))


if __name__ == "__main__":
    main()
