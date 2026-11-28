"""Real compressed-body compatibility probe. No timing/performance claims."""
import argparse, gzip, hashlib, http.client, http.server, json, os
from pathlib import Path
import socket, subprocess, tempfile, threading, time

p=argparse.ArgumentParser()
p.add_argument('--native',required=True);p.add_argument('--control',required=True)
p.add_argument('--output',type=Path,required=True);a=p.parse_args()
a.output.mkdir(parents=True,exist_ok=False)
normal=bytes(range(256))*1024
high_ratio=b'bounded-streaming-gzip\x00'*(200000)
incompressible=hashlib.shake_256(b'bounded-gzip-close-backpressure').digest(4*1024*1024)
seen=[];seen_lock=threading.Lock()
def digest(b):return {'length':len(b),'sha256':hashlib.sha256(b).hexdigest()}
def payload(path):return incompressible if path=='/incompressible-close' else high_ratio if path=='/high-ratio' else b'' if path=='/empty' else normal
def compressed(path):
 data=payload(path)
 if path=='/concat':return gzip.compress(data[:100001],mtime=0)+gzip.compress(data[100001:],mtime=0)
 if path=='/concat-empty':return gzip.compress(b'',mtime=0)+gzip.compress(data,mtime=0)+gzip.compress(b'',mtime=0)
 result=gzip.compress(data,mtime=0)
 if path=='/crc':result=result[:-8]+bytes([result[-8]^1])+result[-7:]
 if path=='/truncated':result=result[:-4]
 if path=='/garbage':result+=b'not-a-gzip-member'
 return result

class Origin(http.server.BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*args):pass
 def answer(self):
  encoding=self.headers.get('Accept-Encoding','')
  with seen_lock:seen.append({'path':self.path,'method':self.command,'encoding':encoding,'encoding_values':self.headers.get_all('Accept-Encoding',[]),'range':self.headers.get('Range','')})
  data=normal if self.path=='/plain' else compressed(self.path)
  self.send_response(200);self.send_header('Content-Type','application/octet-stream')
  if self.path!='/plain':self.send_header('Content-Encoding','gzip')
  if self.path=='/chunked':self.send_header('Transfer-Encoding','chunked')
  elif self.path in ('/close','/incompressible-close'):self.send_header('Connection','close');self.close_connection=True
  else:self.send_header('Content-Length',str(len(data)))
  self.end_headers()
  if self.command=='HEAD':return
  try:
   if self.path=='/chunked':
    for offset in range(0,len(data),7):
     part=data[offset:offset+7];self.wfile.write(f'{len(part):x}\r\n'.encode()+part+b'\r\n');self.wfile.flush()
    self.wfile.write(b'0\r\n\r\n')
   else:
    step=4096 if self.path=='/incompressible-close' else 31
    for offset in range(0,len(data),step):self.wfile.write(data[offset:offset+step]);self.wfile.flush()
  except (BrokenPipeError,ConnectionResetError):pass
 do_GET=do_HEAD=answer

origin=http.server.ThreadingHTTPServer(('127.0.0.1',29581),Origin)
threading.Thread(target=origin.serve_forever,daemon=True).start()
cases=[
 ('fixed','GET','/fixed',{},True,False),
 ('chunked-fragmented','GET','/chunked',{},True,False),
 ('close-delimited','GET','/close',{},True,False),
 ('incompressible-close-backpressure','GET','/incompressible-close',{},True,False),
 ('concatenated-members','GET','/concat',{},True,False),
 ('empty-member','GET','/empty',{},True,False),
 ('empty-concatenated-members','GET','/concat-empty',{},True,False),
 ('high-expansion','GET','/high-ratio',{},True,False),
 ('explicit-gzip','GET','/fixed',{'Accept-Encoding':'gzip'},False,False),
 ('explicit-identity','GET','/fixed',{'Accept-Encoding':'identity'},False,False),
 ('empty-accept-encoding','GET','/fixed',{'Accept-Encoding':'','Range':''},True,False),
 ('range','GET','/fixed',{'Range':'bytes=0-10'},False,False),
 ('head','HEAD','/fixed',{},False,False),
 ('crc-corrupt','GET','/crc',{},True,True),
 ('truncated-member','GET','/truncated',{},True,True),
 ('trailing-garbage','GET','/garbage',{},True,True),
 ('http10-auto','GET','/fixed',{},True,False),
]
results=[]
class SharedReader:
 def __init__(self,file):self.file=file
 def read(self,*args):return self.file.read(*args)
 def readline(self,*args):return self.file.readline(*args)
 def close(self):pass
def perform(method,path,headers,http10=False,slow=False):
 c=socket.create_connection(('127.0.0.1',29580),timeout=8)
 if slow:c.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,65536)
 version='HTTP/1.0' if http10 else 'HTTP/1.1'
 c.sendall((f'{method} {path} {version}\r\nHost: client.example\r\n'+''.join(f'{k}: {v}\r\n' for k,v in headers.items())+'\r\n').encode())
 response=http.client.HTTPResponse(c,method=method);body=b''
 try:
  response.begin()
  if slow:
   chunks=[]
   while part:=response.read(1031):chunks.append(part);time.sleep(.001)
   body=b''.join(chunks)
  else:body=response.read()
  return response,body,None
 except (http.client.HTTPException,ConnectionError,OSError) as e:return response,body,type(e).__name__
 finally:c.close()

try:
 for label,command in [('caddy',[a.control,'run','--config','CONFIG']),('native',[a.native,'29580','127.0.0.1','29581'])]:
  with tempfile.TemporaryDirectory(prefix='native-http-gzip-') as temp:
   folder=Path(temp);config=folder/'caddy.json'
   config.write_text(json.dumps({'admin':{'disabled':True},'apps':{'http':{'servers':{'probe':{'listen':['127.0.0.1:29580'],'routes':[{'handle':[{'handler':'reverse_proxy','upstreams':[{'dial':'127.0.0.1:29581'}]}]}]}}}}}))
   command=[str(config) if x=='CONFIG' else x for x in command]
   log_path=a.output/(label+'.log')
   with log_path.open('w') as log:
    process=subprocess.Popen(command,stdout=log,stderr=log,env=dict(os.environ,ASAN_OPTIONS='detect_leaks=1:abort_on_error=1',XDG_CONFIG_HOME=str(folder/'config'),XDG_DATA_HOME=str(folder/'data')))
    try:
     time.sleep(.6);assert process.poll() is None
     for name,method,path,headers,auto,bad in cases:
      response,body,error=perform(method,path,headers,http10=name.startswith('http10'),slow=name in ('high-expansion','incompressible-close-backpressure'))
      expected=b'' if method=='HEAD' else payload(path) if auto else compressed(path)
      expected_values=([headers['Accept-Encoding']] if 'Accept-Encoding' in headers else [])+(['gzip'] if auto else [])
      expected_encoding=expected_values[0] if expected_values else ''
      with seen_lock: observed=seen[-1].copy()
      ok=error in ('IncompleteRead','RemoteDisconnected','ConnectionResetError') if bad else error is None and response.status==200 and digest(body)==digest(expected)
      ok=ok and observed['encoding']==expected_encoding and observed['encoding_values']==expected_values
      if not bad:
       ok=ok and response.version==(10 if name.startswith('http10') else 11)
       ok=ok and response.getheader('Content-Encoding')==('gzip' if not auto else None)
       if auto:ok=ok and response.getheader('Content-Length')!=str(len(compressed(path)))
      results.append({'variant':label,'case':name,'passed':ok,'error':error,'body':digest(body),'expected':digest(expected),'origin':observed,'headers':dict(response.getheaders()) if response.headers else {},'version':response.version})
      (a.output/'progress.json').write_text(json.dumps(results,indent=2))
     # One connection: compressed reply, then uncompressed reply. Forces
     # request-specific decoder lifetime and correct response boundaries.
     c=socket.create_connection(('127.0.0.1',29580),timeout=8);file=c.makefile('rb')
     c.sendall(b'GET /concat HTTP/1.1\r\nHost: client.example\r\n\r\nGET /plain HTTP/1.1\r\nHost: client.example\r\nAccept-Encoding: identity\r\n\r\nGET /fixed HTTP/1.1\r\nHost: client.example\r\n\r\n')
     bodies=[]
     try:
      for _ in range(3):
       response=http.client.HTTPResponse(c);response.fp=SharedReader(file);response.begin();bodies.append(response.read());response.fp=None
      ok=bodies==[normal,normal,normal]
     except (http.client.HTTPException,OSError) as e:ok=False
     finally:file.close();c.close()
     results.append({'variant':label,'case':'gzip-plain-pipeline','passed':ok,'bodies':[digest(b) for b in bodies]})
    finally:
     process.terminate()
     try:code=process.wait(timeout=8)
     except subprocess.TimeoutExpired:process.kill();code=process.wait()
    text=log_path.read_text()
    if label=='native':assert code==0 and not text,(code,text)
finally:origin.shutdown();origin.server_close()
(a.output/'results.json').write_text(json.dumps(results,indent=2))
terminal={'complete':True,'cases_per_variant':len(cases)+1,'all_checks_passed':all(r['passed'] for r in results),'failed':[r['variant']+':'+r['case'] for r in results if not r['passed']],'performance_qualified':False}
(a.output/'terminal.json').write_text(json.dumps(terminal,indent=2));print(json.dumps(terminal,indent=2))
raise SystemExit(0 if terminal['all_checks_passed'] else 1)
