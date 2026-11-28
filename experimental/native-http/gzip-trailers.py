"""Raw chunked gzip trailer parity probe against actual Go Caddy; no performance claim."""
import argparse,gzip,hashlib,json,os,socket,socketserver,subprocess,threading,time
from pathlib import Path
p=argparse.ArgumentParser(description=__doc__);p.add_argument('--native',type=Path,required=True);p.add_argument('--control',type=Path,required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(exist_ok=False)
cases=[dict(name='declared',size=17003),dict(name='unannounced',size=509,undeclared=True),dict(name='fragmented',size=101,fragmented=True),dict(name='empty',size=0),dict(name='long-trailer',size=8193,long=True),dict(name='concat',size=32771,concat=True)]
def body(c):return hashlib.shake_256(c['name'].encode()).digest(c['size'])
def trailers(c):return {'x-final':['done'],'x-checksum':[hashlib.sha256(body(c)).hexdigest()],'x-repeat':['first','second'],**({'x-long':['t'*3073]} if c.get('long') else {})}
def fields(lines):
 out={}
 for line in lines:
  k,sep,v=line.partition(b':');assert sep
  out.setdefault(k.decode().lower(),[]).append(v.strip().decode())
 return out
class Origin(socketserver.BaseRequestHandler):
 def handle(self):
  f=self.request.makefile('rb')
  try:
   while True:
    req=f.readline().split()
    if not req:return
    h=[]
    while (line:=f.readline()) not in (b'\r\n',b'') :h.append(line)
    c=next(x for x in cases if req[1].decode()=='/'+x['name']);assert fields(h).get('accept-encoding')==['gzip']
    data=body(c);z=gzip.compress(data,mtime=0)
    if c.get('concat'):z=gzip.compress(data[:101],mtime=0)+gzip.compress(data[101:],mtime=0)
    tail=trailers(c);head=b'HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Encoding: gzip\r\nTransfer-Encoding: chunked\r\n'
    if not c.get('undeclared'):head+=('Trailer: '+', '.join(tail)+'\r\n').encode()
    self.request.sendall(head+b'\r\n')
    for pos in range(0,len(z),509):
     part=z[pos:pos+509];self.request.sendall(('%x;probe=1\r\n'%len(part)).encode()+part+b'\r\n')
    wire=b'0\r\n'+b''.join((k+': '+v+'\r\n').encode() for k,vs in tail.items() for v in vs)+b'\r\n'
    if c.get('fragmented'):
     for b in wire:self.request.sendall(bytes([b]))
    else:self.request.sendall(wire)
  except (BrokenPipeError,ConnectionResetError):pass
  finally:f.close()
class Server(socketserver.ThreadingTCPServer):allow_reuse_address=True;daemon_threads=True
origin=Server(('127.0.0.1',29681),Origin);threading.Thread(target=origin.serve_forever,daemon=True).start()
def response(f):
 status=f.readline().decode().strip();lines=[]
 while (line:=f.readline()) not in (b'\r\n',b'') :lines.append(line)
 h=fields(lines);assert status=='HTTP/1.1 200 OK' and h.get('transfer-encoding')==['chunked']
 data=bytearray();tail=[]
 while True:
  n=int(f.readline().split(b';',1)[0],16)
  if not n:break
  block=f.read(n);assert len(block)==n and f.read(2)==b'\r\n';data.extend(block)
 while (line:=f.readline()) not in (b'\r\n',b''):tail.append(line)
 return h,bytes(data),fields(tail)
rows=[];config={'admin':{'disabled':True},'apps':{'http':{'servers':{'probe':{'listen':['127.0.0.1:29680'],'routes':[{'handle':[{'handler':'reverse_proxy','upstreams':[{'dial':'127.0.0.1:29681'}]}]}]}}}}};cp=a.output/'caddy.json';cp.write_text(json.dumps(config))
try:
 for variant,cmd in [('caddy',[str(a.control.resolve()),'run','--config',str(cp.resolve())]),('native',[str(a.native.resolve()),'29680','127.0.0.1','29681'])]:
  with (a.output/(variant+'.log')).open('w') as log:
   proc=subprocess.Popen(cmd,stdout=log,stderr=log,env=dict(os.environ,ASAN_OPTIONS='detect_leaks=1:abort_on_error=1',XDG_CONFIG_HOME=str(a.output.resolve()/'config'),XDG_DATA_HOME=str(a.output.resolve()/'data')))
   try:
    deadline=time.monotonic()+15
    while True:
     assert proc.poll() is None
     try:
      with socket.create_connection(('127.0.0.1',29680),timeout=.2):break
     except OSError:
      if time.monotonic()>deadline:raise
      time.sleep(.05)
    for pipeline in (False,True):
     with socket.create_connection(('127.0.0.1',29680),timeout=8) as conn:
      f=conn.makefile('rb')
      for c in cases:
       conn.sendall(('GET /'+c['name']+' HTTP/1.1\r\nHost: client.example\r\nTE: trailers\r\n\r\n').encode())
       if not pipeline:
        h,data,t=response(f);expected=body(c);declared=sorted(k.strip().lower() for v in h.get('trailer',[]) for k in v.split(','))
        ok=data==expected and t==trailers(c) and 'content-encoding' not in h and 'content-length' not in h and declared==([] if c.get('undeclared') else sorted(trailers(c)))
        rows.append({'variant':variant,'case':c['name'],'pipeline':False,'passed':ok,'body_sha256':hashlib.sha256(data).hexdigest(),'expected_sha256':hashlib.sha256(expected).hexdigest(),'body_bytes':len(data),'trailer_values':t,'declared':declared,'headers':h})
      if pipeline:
       for c in cases:
        h,data,t=response(f);declared=sorted(k.strip().lower() for v in h.get('trailer',[]) for k in v.split(','));ok=data==body(c) and t==trailers(c) and declared==([] if c.get('undeclared') else sorted(trailers(c))) and 'content-encoding' not in h
        rows.append({'variant':variant,'case':c['name'],'pipeline':True,'passed':ok,'body_sha256':hashlib.sha256(data).hexdigest(),'trailer_values':t,'declared':declared})
      (a.output/'progress.json').write_text(json.dumps(rows,indent=2))
      f.close()
   finally:
    proc.terminate();code=proc.wait(timeout=8)
   if variant=='native':assert code==0 and not (a.output/'native.log').read_text()
finally:origin.shutdown();origin.server_close()
(a.output/'results.json').write_text(json.dumps(rows,indent=2));terminal={'complete':True,'cases_per_variant':len(cases)*2,'control_passed':sum(x['passed'] for x in rows if x['variant']=='caddy'),'native_passed':sum(x['passed'] for x in rows if x['variant']=='native'),'all_checks_passed':all(x['passed'] for x in rows),'performance_qualified':False};(a.output/'terminal.json').write_text(json.dumps(terminal,indent=2));print(json.dumps(terminal),flush=True);raise SystemExit(0 if terminal['all_checks_passed'] else 1)
