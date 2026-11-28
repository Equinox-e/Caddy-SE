"""Differential static responder wire checks against full Caddy; no load score."""
from pathlib import Path
import argparse,json,socket,subprocess,tempfile,time,os,email.utils,http.client
p=argparse.ArgumentParser();p.add_argument('--native',required=True);p.add_argument('--control',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(exist_ok=False);rows=[]
profiles=[('text',b'ordinary-control-http',1),('empty',b'',0),('array',b' [1,2]\n',2),('nul',b'nul\0byte',1),('boundary',b'x'*2048,1)]
def free_port():
 with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]

def verify_date_refresh(port, body):
 conn=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
 try:
  def request_date():
   conn.request('GET','/')
   with conn.getresponse() as response:
    assert response.status==200 and response.read()==body
    return email.utils.parsedate_to_datetime(response.getheader('Date')).timestamp()
  first=request_date()
  original=conn.sock
  deadline=time.monotonic()+3
  while time.time()<first+1:
   assert time.monotonic()<deadline,'wall clock did not advance'
   time.sleep(.02)
  assert request_date()>first and conn.sock is original and original is not None
 finally:
  conn.close()

cases=[('get',b'GET / HTTP/1.1\r\nHost: test.invalid\r\n\r\n',['GET']),('head',b'HEAD / HTTP/1.1\r\nHost: test.invalid\r\n\r\n',['HEAD']),('http10',b'GET / HTTP/1.0\r\n\r\n',['GET']),('http10-keepalive',b'GET / HTTP/1.0\r\nConnection: keep-alive\r\n\r\n',['GET']),('close',b'GET / HTTP/1.1\r\nHost: test.invalid\r\nConnection: close\r\n\r\n',['GET']),('post',b'POST / HTTP/1.1\r\nHost: test.invalid\r\nContent-Length: 3\r\n\r\nabc',['POST']),('chunked',b'POST / HTTP/1.1\r\nHost: test.invalid\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n',['POST']),('expect',b'POST / HTTP/1.1\r\nHost: test.invalid\r\nContent-Length: 3\r\nExpect: 100-continue\r\n\r\n',['POST']),('large-header-only',b'POST / HTTP/1.1\r\nHost: test.invalid\r\nContent-Length: 262144\r\n\r\n',['POST']),('connect',b'CONNECT target.invalid:443 HTTP/1.1\r\nHost: target.invalid:443\r\n\r\n',['CONNECT']),('upgrade',b'GET / HTTP/1.1\r\nHost: test.invalid\r\nConnection: upgrade\r\nUpgrade: websocket\r\n\r\n',['GET']),('options-star',b'OPTIONS * HTTP/1.1\r\nHost: test.invalid\r\n\r\n',['OPTIONS']),('pipeline',b'HEAD / HTTP/1.1\r\nHost: test.invalid\r\n\r\nGET / HTTP/1.1\r\nHost: test.invalid\r\n\r\nPOST / HTTP/1.1\r\nHost: test.invalid\r\nContent-Length: 3\r\n\r\nabc',['HEAD','GET','POST']),('malformed-chunk-body',b'POST / HTTP/1.1\r\nHost: test.invalid\r\nTransfer-Encoding: chunked\r\n\r\nq\r\n',['POST'])]
def read_response(reader,method):
 line=reader.readline();assert line.startswith(b'HTTP/'),line;version,status,_=line.decode().strip().split(' ',2);headers={}
 while True:
  line=reader.readline();assert line
  if line==b'\r\n':break
  name,value=line.split(b':',1);headers[name.lower().decode()]=value.strip().decode()
 assert int(status)==200,(status,headers)
 assert 'date' in headers and abs(time.time()-email.utils.parsedate_to_datetime(headers.pop('date')).timestamp())<5
 if method=='HEAD':body=b''
 elif headers.get('transfer-encoding')=='chunked':
  body=b''
  while True:
   size=int(reader.readline().split(b';')[0],16)
   if not size:
    assert reader.readline()==b'\r\n';break
   chunk=reader.read(size);assert len(chunk)==size and reader.read(2)==b'\r\n';body+=chunk
 elif 'content-length' in headers:
  length=int(headers['content-length']);body=reader.read(length);assert len(body)==length
 else:body=reader.read()
 return {'version':version,'status':int(status),'headers':headers,'body_hex':body.hex()}
date_refresh_verified=False
try:
 for label,body,mime in profiles:
  outputs={}
  for variant in ('control','native'):
   directory=a.output/(label+'-'+variant);directory.mkdir();listener=socket.socket();listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);listener.bind(('127.0.0.1',0));listener.listen(31);port=listener.getsockname()[1];payload=tempfile.TemporaryFile();payload.write(bytes([mime])+body);payload.seek(0)
   config={'admin':{'disabled':True},'logging':{'logs':{'default':{'level':'ERROR'}}},'apps':{'http':{'servers':{'test':{'listen':[f'127.0.0.1:{port}'],'routes':[{'handle':[{'handler':'static_response','body':body.decode(),'status_code':200}]}]}}}}};(directory/'caddy.json').write_text(json.dumps(config))
   if variant=='control':listener.close();command=[a.control,'run','--config',str(directory/'caddy.json')];fds=()
   else:command=[a.native,'--static-fd',str(listener.fileno()),str(payload.fileno())];fds=(listener.fileno(),payload.fileno())
   log=(directory/'runtime.log').open('w');process=None
   try:
    process=subprocess.Popen(command,pass_fds=fds,stdout=log,stderr=subprocess.STDOUT,env={**os.environ,'ASAN_OPTIONS':'detect_leaks=1:abort_on_error=1','XDG_CONFIG_HOME':str(directory/'config'),'XDG_DATA_HOME':str(directory/'data')});listener.close();payload.close()
    for _ in range(100):
     assert process.poll() is None
     try:s=socket.create_connection(('127.0.0.1',port),timeout=.1);s.close();break
     except OSError:time.sleep(.02)
    outputs[variant]={}
    for name,request,methods in cases:
     with socket.create_connection(('127.0.0.1',port),timeout=3) as s:
      s.sendall(request)
      with s.makefile('rb') as reader:outputs[variant][name]=[read_response(reader,method) for method in methods]
     (directory/(name+'.json')).write_text(json.dumps(outputs[variant][name],indent=2))
    if variant=='native' and label=='text':
     verify_date_refresh(port,body)
     date_refresh_verified=True
   finally:
    listener.close();payload.close()
    if process is not None:process.terminate();assert process.wait(timeout=10)==0
    log.close()
   if variant=='native':assert not (directory/'runtime.log').read_text()
  for name,_,_ in cases:
   equal=outputs['native'][name]==outputs['control'][name];rows.append({'profile':label,'case':name,'equal':equal,'control':outputs['control'][name],'native':outputs['native'][name]})
  (a.output/(label+'-comparison.json')).write_text(json.dumps(rows[-len(cases):],indent=2))
 terminal={'complete':True,'cases':len(rows),'all_equal':all(x['equal'] for x in rows),'date_refresh_verified':date_refresh_verified,'rows':rows,'performance_qualified':False};assert terminal['all_equal'] and date_refresh_verified,'static wire behavior differs'
except BaseException as e:terminal={'complete':False,'error':repr(e),'rows':rows};raise
finally:(a.output/'terminal.json').write_text(json.dumps(terminal,indent=2));print(json.dumps({k:v for k,v in terminal.items() if k!='rows'}))
