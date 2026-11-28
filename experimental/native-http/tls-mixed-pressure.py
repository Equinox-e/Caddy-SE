# Copyright 2026 Bedolaga-Caddy contributors. SPDX-License-Identifier: Apache-2.0
"""Functional regression: small/large keepalive replies while slow TLS readers stall."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import argparse,json,socket,ssl,subprocess,tempfile,threading,time

def main():
 parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('worker',type=Path);args=parser.parse_args()
 payload=bytes(range(251))*(32*1024*1024//251+1)
 sizes=(1024,524288,32*1024*1024);digests={n:sha256(memoryview(payload)[:n]).hexdigest() for n in sizes}
 finished=[threading.Event() for _ in range(4)];started=[threading.Event() for _ in range(4)]
 class Origin(BaseHTTPRequestHandler):
  protocol_version='HTTP/1.1'
  def log_message(self,*unused):pass
  def do_GET(self):
   parts=self.path.strip('/').split('/');n=int(parts[0]);assert n in sizes
   self.send_response(200);self.send_header('Content-Length',str(n));self.end_headers()
   if len(parts)>1:started[int(parts[1])].set()
   try:self.wfile.write(memoryview(payload)[:n]);self.wfile.flush()
   except (BrokenPipeError,ConnectionResetError):self.close_connection=True
   finally:
    if len(parts)>1:finished[int(parts[1])].set()
 def stop(proc):
  if proc.poll() is None:
   proc.terminate()
   try:proc.wait(timeout=5)
   except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=5);raise
 with ExitStack() as stack:
  folder=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='native-mixed-pressure-')))
  cert,key=folder/'cert.pem',folder/'key.pem'
  subprocess.run(['openssl','req','-x509','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256','-nodes','-keyout',str(key),'-out',str(cert),'-days','1','-subj','/CN=127.0.0.1','-addext','subjectAltName=IP:127.0.0.1'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  origin=stack.enter_context(ThreadingHTTPServer(('127.0.0.1',0),Origin))
  threading.Thread(target=origin.serve_forever,daemon=True).start();stack.callback(origin.shutdown)
  listener=stack.enter_context(socket.create_server(('127.0.0.1',0)));port=listener.getsockname()[1]
  log=stack.enter_context((folder/'worker.log').open('wb'))
  proc=subprocess.Popen([str(args.worker.resolve(strict=True)),'--tls-fd',str(listener.fileno()),'127.0.0.1',str(origin.server_port),str(cert),str(key)],pass_fds=(listener.fileno(),),stdout=log,stderr=log);stack.callback(stop,proc);listener.close()
  context=ssl.create_default_context(cafile=str(cert));context.minimum_version=context.maximum_version=ssl.TLSVersion.TLSv1_3;context.set_alpn_protocols(['http/1.1'])
  def connect():
   c=HTTPSConnection('127.0.0.1',port,context=context,timeout=4);c.connect();stack.callback(c.close)
   assert c.sock.version()=='TLSv1.3' and c.sock.selected_alpn_protocol()=='http/1.1';return c
  for _ in range(100):
   assert proc.poll() is None,(proc.returncode,(folder/'worker.log').read_text())
   try:first=connect();break
   except ConnectionRefusedError:time.sleep(.02)
  else:raise RuntimeError('worker readiness timeout')
  fast=[first]+[connect() for _ in range(15)];slow=[connect() for _ in range(4)]
  for i,c in enumerate(slow):c.request('GET',f'/{sizes[-1]}/{i}')
  assert all(event.wait(3) for event in started)
  time.sleep(.5);assert not any(event.is_set() for event in finished),'slow reader did not backpressure origin'
  def request(item):
   c,n=item;c.request('GET',f'/{n}',headers={'X-Forwarded-For':'192.0.2.99'})
   with c.getresponse() as response:
    assert response.status==200 and response.length==n
    digest=sha256();total=0
    while block:=response.read(16384):digest.update(block);total+=len(block)
    assert total==n and digest.hexdigest()==digests[n]
   return n
  with ThreadPoolExecutor(max_workers=16) as pool:
   for turn in range(8):
    n=sizes[turn%2];values=list(pool.map(request,[(c,n) for c in fast]));assert len(values)==16
    assert proc.poll() is None
   assert not any(event.is_set() for event in finished),'origin completed despite unread 32MiB bodies'
   # Abort two blocked writes and drain the other two completely. This exercises
   # simultaneous retirement/reuse and exact pending SSL_write ownership.
   for c in slow[:2]:c.close()
   for c in slow[2:]:
    with c.getresponse() as response:
     digest=sha256();total=0
     while block:=response.read(65536):digest.update(block);total+=len(block)
     assert total==sizes[-1] and digest.hexdigest()==digests[sizes[-1]]
   for turn in range(8):
    n=sizes[(turn+1)%2];assert len(list(pool.map(request,[(c,n) for c in fast])))==16
  assert proc.poll() is None
  print(json.dumps({'mixed_small_large_keepalive_requests':256,'fast_connections':16,'blocked_slow_readers':4,'slow_body_bytes':sizes[-1],'aborted_slow_readers':2,'fully_verified_slow_readers':2,'fast_clients_progressed_during_backpressure':True,'all_body_hashes_valid':True}),flush=True)
 print('mixed_pressure_low_high_transition_passed=true')
if __name__=='__main__':main()
