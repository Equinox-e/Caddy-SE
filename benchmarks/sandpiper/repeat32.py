import asyncio
async def handle(r,w):
 try:
  for i in range(10):
   async with asyncio.timeout(6):
    h=await r.readuntil(b'\r\n\r\n')
    assert b'Expect: 100-continue' in h
    l,=[int(a.partition(b':')[2]) for a in h.splitlines() if a.lower().startswith(b'content-length:')]
    assert 8<=l<=1048576
    w.write(b'HTTP/1.1 100 Continue\r\n\r\n')
    await w.drain()
    data=await r.readexactly(l)
    if l==640:data=data*8;l=len(data)
    end=b'Connection: close' in h
    w.write(b'HTTP/1.1 200 OK\r\nConnection: '+(b'close' if end else b'keep-alive')+b'\r\nX-Ordinal: '+str(i).encode()+b'\r\nContent-Length: '+str(l).encode()+b'\r\n\r\n'+data)
    await w.drain()
    if end:break
 finally:
  w.close()
  await w.wait_closed()
async def main():
 async with await asyncio.start_server(handle,'127.0.0.1',7675) as s:await s.serve_forever()
asyncio.run(main())
