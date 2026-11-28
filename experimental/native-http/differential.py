from pathlib import Path
import http.server,threading,socket,http.client,subprocess,tempfile,os,json,time,hashlib,struct
import argparse
parser=argparse.ArgumentParser();parser.add_argument('--policy-cases',action='store_true');parser.add_argument('--root',type=Path,default=Path(__file__).resolve().parent);parser.add_argument('--native',type=Path);parser.add_argument('--control',required=True);parser.add_argument('--output',type=Path);args=parser.parse_args();root=args.root.resolve();output=args.output.resolve() if args.output else root/'differential';output.mkdir(exist_ok=True)
native=str(args.native.resolve() if args.native else root/'native-http-asan')
policy_enabled=args.policy_cases
header_release=threading.Event();header_timeout=threading.Event()
fixed_release=threading.Event();fixed_headers_sent=threading.Event()
class Origin(http.server.BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*args):pass
 def handle_expect_100(self):
  return True if self.path in ['/expect-ignore','/expect-late'] else super().handle_expect_100()
 def answer(self):
  if self.path=='/expect-late':
   time.sleep(1.2);self.send_response_only(100);self.end_headers();self.wfile.flush()
  body=b''
  if self.headers.get('Transfer-Encoding','').lower()=='chunked':
   while True:
    line=self.rfile.readline();size=int(line.split(b';',1)[0],16)
    if not size:
     while self.rfile.readline()!=b'\r\n':pass
     break
    body+=self.rfile.read(size);assert self.rfile.read(2)==b'\r\n'
  else:
   length=int(self.headers.get('Content-Length',0));body=self.rfile.read(length)
   if len(body)!=length:return
  if self.path=='/upgrade' and self.headers.get('Upgrade','').lower()=='websocket':
   self.send_response(101);self.send_header('Connection','Upgrade');self.send_header('Upgrade','websocket');self.end_headers();self.wfile.flush()
   while chunk:=self.rfile.read(5):self.wfile.write(chunk);self.wfile.flush()
   return
  if self.path=='/slow-fixed':
   self.send_response(200);self.send_header('Content-Type','application/octet-stream');self.send_header('Content-Length','1');self.end_headers();self.wfile.flush();fixed_headers_sent.set()
   assert fixed_release.wait(5);self.wfile.write(b'X');return
  if self.path=='/slow-header':
   self.send_response(200);self.send_header('Content-Type','text/event-stream');self.send_header('Content-Length','1');self.end_headers();self.wfile.flush()
   if not header_release.wait(5):header_timeout.set()
   self.wfile.write(b'X');return
  if self.path in ['/large','/chunked-response']:
   data=bytes(range(256))*512;self.send_response(200);self.send_header('Content-Type','application/octet-stream')
   if self.path=='/large':self.send_header('Content-Length',str(len(data)))
   else:self.send_header('Transfer-Encoding','chunked');self.send_header('Trailer','X-Origin')
   self.end_headers()
   if self.path=='/large':self.wfile.write(data)
   else:
    for pos in range(0,len(data),997):
     part=data[pos:pos+997];self.wfile.write(('%x\r\n'%len(part)).encode()+part+b'\r\n');self.wfile.flush()
    self.wfile.write(b'0\r\nX-Origin: yes\r\n\r\n');self.wfile.flush()
   return
  value={'path':self.path,'method':self.command,'headers':{k.lower():v for k,v in self.headers.items()},'body_sha256':hashlib.sha256(body).hexdigest(),'body_size':len(body)};data=json.dumps(value,sort_keys=True).encode()
  self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(data)));self.end_headers()
  if self.command!='HEAD':self.wfile.write(data)
 do_GET=do_POST=do_HEAD=do_OPTIONS=answer
origin=http.server.ThreadingHTTPServer(('127.0.0.1',29381),Origin);threading.Thread(target=origin.serve_forever,daemon=True).start()
base=[('Host','client.example'),('Accept-Encoding','identity')]
def make(method,path,fields=(),body=b''):
 return (method+' '+path+' HTTP/1.1\r\n'+''.join(k+': '+v+'\r\n' for k,v in [*base,*fields])+'\r\n').encode()+body
cases=[('escaped-and-spoofed',make('GET','/a%2Fb?x=1',[('X-Forwarded-For','forged'),('X-Forwarded-Proto','https'),('X-Forwarded-Host','forged.example'),('Remote_user','inject'),('Connection','X-Hop'),('X-Hop','strip')])),('absolute-form',make('GET','http://authority.example/a%2Fb?x=1')),('fixed-body',make('POST','/fixed',[('Content-Length','131072')],bytes(range(256))*512)),('chunked-body',make('POST','/chunked',[('Transfer-Encoding','chunked')],b'5\r\nhello\r\n0\r\n\r\n')),('chunked-trailer',make('POST','/trailers',[('Transfer-Encoding','chunked'),('Trailer','X-Allowed')],b'5\r\nhello\r\n0\r\nX-Allowed: yes\r\n\r\n')),('missing-host',b'GET / HTTP/1.1\r\n\r\n'),('duplicate-host',make('GET','/',[('Host','another')])),('conflicting-length',make('POST','/',[('Content-Length','3'),('Content-Length','4')],b'abcd')),('duplicate-equal-length',make('POST','/',[('Content-Length','4'),('Content-Length','4')],b'abcd')),('bad-header-name',make('GET','/',[('Bad Header','invalid')])),('unknown-method',make('BLAH','/unknown'))]
if args.policy_cases:
 # These are policy cases a replacement frontend must preserve, not just throughput fixtures.
 cases.extend([
  ('empty-host',b'GET / HTTP/1.1\r\nHost: \r\n\r\n'),
  ('http10-no-host',b'GET /legacy HTTP/1.0\r\n\r\n'),
  ('http10-no-host-identity',b'GET /legacy HTTP/1.0\r\nAccept-Encoding: identity\r\n\r\n'),
  ('http10-empty-host-identity',b'GET /legacy HTTP/1.0\r\nHost: \r\nAccept-Encoding: identity\r\n\r\n'),
  ('http10-absolute-no-host-identity',b'GET http://authority.example/legacy HTTP/1.0\r\nAccept-Encoding: identity\r\n\r\n'),
  ('http10-host',b'GET /legacy HTTP/1.0\r\nHost: client.example\r\n\r\n'),
  ('obs-fold',b'GET /fold HTTP/1.1\r\nHost: client.example\r\nX-Fold: one\r\n two\r\n\r\n'),
  ('fold-with-identity',make('GET','/fold-identity',[('X-Fold','one\r\n two')])),
  ('fold-colon',make('GET','/fold-colon',[('X-Fold','one\r\n two: three')])),
  ('fold-empty-lines',make('GET','/fold-empty',[('X-Fold','one \t\r\n \t\r\n\t two \t\r\n three')])),
  ('fold-hop-nomination',make('GET','/fold-hop',[('Connection','keep-alive,\r\n X-Hop'),('X-Hop','strip')])),
  ('fold-content-length',make('POST','/fold-length',[('Content-Length','\r\n 4')],b'data')),
  ('orphan-fold',b'GET / HTTP/1.1\r\n X-Orphan: bad\r\nHost: client.example\r\n\r\n'),
  ('unknown-expectation',make('POST','/expect',[('Content-Length','4'),('Expect','unsupported')],b'data')),
  ('expect-empty',make('POST','/expect',[('Content-Length','4'),('Expect','')],b'data')),
  ('expect-comma',make('POST','/expect',[('Content-Length','4'),('Expect','other, 100-continue')],b'data')),
  ('expect-continue-with-wait',make('POST','/expect-ignore',[('Content-Length','4'),('Expect','100-continue')],b'data')),
  ('expect-continue',make('POST','/expect',[('Content-Length','4'),('Expect','100-continue')],b'data')),
  ('options-asterisk',make('OPTIONS','*')),
  ('options-body',make('OPTIONS','*',[('Content-Length','4')],b'data')),
  ('options-chunked',make('OPTIONS','*',[('Transfer-Encoding','chunked')],b'4\r\ndata\r\n0\r\n\r\n')),
  ('options-oversize',make('OPTIONS','*',[('Content-Length','8192')],b'x'*8192)),
  ('options-expect-ready',make('OPTIONS','*',[('Content-Length','4'),('Expect','100-continue')],b'data')),
  ('options-expect-wait',make('OPTIONS','*',[('Content-Length','4'),('Expect','100-continue')],b'data')),
  ('transfer-encoding-and-length',make('POST','/te-cl',[('Content-Length','100'),('Transfer-Encoding','chunked')],b'4\r\ndata\r\n0\r\n\r\n')),
  ('client-connection-close',make('GET','/close',[('Connection','close')])),
  ('content-length-leading-zero',make('POST','/cl-zero',[('Content-Length','0004')],b'data')),
 ])
cases.extend([('large-response',make('GET','/large')),('chunked-response',make('GET','/chunked-response'))])
def wire_response(file,method='GET'):
 line=file.readline();assert line,(method,'EOF');parts=line.split(b' ',2);assert len(parts)==3,line;status=int(parts[1]);headers={}
 while True:
  line=file.readline();assert line
  if line==b'\r\n':break
  key,value=line.split(b':',1);headers[key.decode().lower()]=value.strip().decode()
 data=b'' if method=='HEAD' or status<200 else file.read(int(headers.get('content-length','0')))
 if status>=200 and method!='HEAD':assert len(data)==int(headers.get('content-length','0'))
 return status,headers,data
variants=[('caddy', [args.control,'run','--config','CONFIG']),('native',[native,'29380','127.0.0.1','29381'])];results=[]
try:
 for label,args in variants:
  with tempfile.TemporaryDirectory(prefix='native-http-diff-') as temp:
   folder=Path(temp);config={'admin':{'disabled':True},'apps':{'http':{'servers':{'bench':{'listen':['127.0.0.1:29380'],'routes':[{'handle':[{'handler':'reverse_proxy','upstreams':[{'dial':'127.0.0.1:29381'}]}]}]}}}}};(folder/'caddy.json').write_text(json.dumps(config));args=[str(folder/'caddy.json') if x=='CONFIG' else x for x in args]
   log_path=output/(label+'.log')
   with log_path.open('w') as log:
    process=subprocess.Popen(args,stdout=log,stderr=log,env=dict(os.environ,ASAN_OPTIONS='detect_leaks=1:abort_on_error=1',XDG_CONFIG_HOME=str(folder/'config'),XDG_DATA_HOME=str(folder/'data')))
    try:
     time.sleep(.6);assert process.poll() is None
     for name,request in cases:
      c=socket.create_connection(('127.0.0.1',29380),timeout=5)
      try:
       if name in ['expect-continue-with-wait','options-expect-wait']:
        head,body=request.split(b'\r\n\r\n',1);c.sendall(head+b'\r\n\r\n');interim=b''
        while not interim.endswith(b'\r\n\r\n'):
         part=c.recv(1);assert part;interim+=part
        assert interim.startswith(b'HTTP/1.1 100 '),interim;c.sendall(body)
       else:c.sendall(request)
       response=http.client.HTTPResponse(c);response.begin();data=response.read();row={'variant':label,'case':name,'status':response.status,'version':response.version,'response_headers':{k.lower():v for k,v in response.getheaders()},'payload':None}
       if response.status==200:row['payload']=({'size':len(data),'sha256':hashlib.sha256(data).hexdigest()} if name in ['large-response','chunked-response'] else (json.loads(data) if data else {'size':0,'sha256':hashlib.sha256(data).hexdigest()}))
       else:row['error_body']=data.decode(errors='replace')
       results.append(row)
      except Exception as error:results.append({'variant':label,'case':name,'error':str(error)})
      finally:c.close()
     # One socket, mixed-method pipelining, followed by another keepalive request.
     c=socket.create_connection(('127.0.0.1',29380),timeout=5);file=c.makefile('rb');pipeline=[('GET','/one'),('HEAD','/head'),('POST','/post'),('GET','/last')]
     c.sendall(b''.join(make(m,path,[('Content-Length','4')] if m=='POST' else [],b'data' if m=='POST' else b'') for m,path in pipeline));values=[]
     for method,path in pipeline:
      # Reuse one buffered reader; HTTPResponse instances otherwise prefetch and lose bytes.
      response=http.client.HTTPResponse(c,method=method);response.fp=file;response.begin();length=int(response.getheader('Content-Length','0'));data=file.read(length) if method!='HEAD' else b'';values.append({'status':response.status,'path':json.loads(data)['path'] if data else None});response.fp=None
     c.sendall(make('GET','/keepalive'));response=http.client.HTTPResponse(c);response.fp=file;response.begin();data=file.read(int(response.getheader('Content-Length')));values.append({'status':response.status,'path':json.loads(data)['path']});file.close();c.close();results.append({'variant':label,'case':'pipeline-head-keepalive','values':values})
     # Exercise the bounded method queue beyond its128 entries.
     c=socket.create_connection(('127.0.0.1',29380),timeout=10);file=c.makefile('rb');methods=['HEAD' if i%33==0 else 'OPTIONS' if i%17==0 else 'GET' for i in range(201)];c.sendall(b''.join(make(methods[i],'*' if methods[i]=='OPTIONS' else '/q'+str(i)) for i in range(201)));paths=[]
     for i in range(201):
      response=http.client.HTTPResponse(c,method=methods[i]);response.fp=file;response.begin();data=file.read(int(response.getheader('Content-Length'))) if methods[i]!='HEAD' else b'';paths.append(json.loads(data)['path'] if data else None);response.fp=None
     assert paths==['/q'+str(i) if methods[i] not in ['HEAD','OPTIONS'] else None for i in range(201)];file.close();c.close();results.append({'variant':label,'case':'pipeline-201','values':paths})
     c=socket.create_connection(('127.0.0.1',29380),timeout=5);c.sendall(make('GET','/upgrade',[('Connection','Upgrade'),('Upgrade','websocket')]));response=http.client.HTTPResponse(c);response.begin();assert response.status==101;response.close();c.sendall(b'hello');echo=b''
     while len(echo)<5:echo+=c.recv(5-len(echo))
     assert echo==b'hello';c.shutdown(socket.SHUT_WR);c.close();results.append({'variant':label,'case':'upgrade-echo','values':echo.decode()})
     header_release.clear();header_timeout.clear();conn=http.client.HTTPConnection('127.0.0.1',29380,timeout=3);conn.request('GET','/slow-header',headers={'Accept-Encoding':'identity'});response=conn.getresponse();assert response.status==200 and not header_timeout.is_set();header_release.set();assert response.read()==b'X';conn.close();results.append({'variant':label,'case':'stream-header-before-body','values':True})
     if policy_enabled:
      # Split each possible terminator seam; also preserve an adjacent body
      # and pipelined request after a header larger than an I/O block.
      for split in (1,2,3):
       c=socket.create_connection(('127.0.0.1',29380),timeout=5);file=c.makefile('rb');head=make('POST','/split',[('Content-Length','4'),('X-Long','a'*8192)])
       c.sendall(head[:-split]);time.sleep(.02);c.sendall(head[-split:]+b'da');time.sleep(.01);c.sendall(b'ta'+make('GET','/after-split'))
       status,headers,data=wire_response(file);payload=json.loads(data);assert status==200 and payload['body_size']==4 and payload['headers']['x-long']=='a'*8192
       status,headers,data=wire_response(file);assert status==200 and json.loads(data)['path']=='/after-split';file.close();c.close()
      results.append({'variant':label,'case':'fragmented-header-body-pipeline','values':True})
      fixed_release.clear();fixed_headers_sent.clear();c=socket.create_connection(('127.0.0.1',29380),timeout=5);c.sendall(make('GET','/slow-fixed'));assert fixed_headers_sent.wait(3);c.settimeout(.2)
      try:early=c.recv(1)
      except socket.timeout:early=None
      finally:fixed_release.set()
      assert early is None,'Ordinary fixed-length headers flushed before body';c.settimeout(5);response=http.client.HTTPResponse(c);response.begin();assert response.status==200 and response.read()==b'X';c.close()
      results.append({'variant':label,'case':'fixed-headers-wait-for-body','values':True})
      traces=[]
      for path in ['/expect','/expect-ignore','/expect-late']:
       c=socket.create_connection(('127.0.0.1',29380),timeout=5);file=c.makefile('rb');request=make('POST',path,[('Content-Length','4'),('Expect','100-continue')]);c.sendall(request);values=[];body_sent=False
       while True:
        status,headers,data=wire_response(file);values.append(status)
        if status==100 and not body_sent:c.sendall(b'data');body_sent=True
        if status>=200:
         assert status==200 and json.loads(data)['body_size']==4
         break
       # Reuse the socket after the complete response: detects surplus 100s.
       c.sendall(make('GET','/after-continue'));status,headers,data=wire_response(file);assert status==200 and json.loads(data)['path']=='/after-continue'
       traces.append({'path':path,'statuses':values});file.close();c.close()
      # Go's transport body writer and Got1xx callback can race: an origin
      # 100 may be followed/preceded by the automatic one. Both valid traces
      # must precede final200 and leave keepalive framing intact. Retain raw
      # traces, compare the protocol invariant instead of thread scheduling.
      assert all(t['statuses'][-1]==200 and 1<=len(t['statuses'])-1<=2 and all(code==100 for code in t['statuses'][:-1]) for t in traces)
      results.append({'variant':label,'case':'continue-wire-order','wire_traces':traces,'values':[{'path':t['path'],'continued':True,'final':t['statuses'][-1]} for t in traces]})
      c=socket.create_connection(('127.0.0.1',29380),timeout=10);c.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4096);file=c.makefile('rb')
      c.sendall(make('GET','/large')+make('OPTIONS','*',[('Content-Length','4')],b'data')+make('POST','/expect-ignore',[('Content-Length','4'),('Expect','100-continue')]))
      time.sleep(.15);status,headers,data=wire_response(file);assert status==200 and data==bytes(range(256))*512
      status,headers,data=wire_response(file);assert status==200 and not data
      status,headers,data=wire_response(file);assert status==100 and not data;c.sendall(b'data')
      status,headers,data=wire_response(file);assert status==200 and json.loads(data)['body_size']==4
      c.sendall(make('GET','/ordered-after'));status,headers,data=wire_response(file);assert status==200 and json.loads(data)['path']=='/ordered-after';file.close();c.close()
      results.append({'variant':label,'case':'large-local-continue-order','values':True})
      # Closing before Continue must unlink pending timers and free both FDs.
      held=[socket.create_connection(('127.0.0.1',29380),timeout=5) for _ in range(32)]
      for sock in held:sock.sendall(make('POST','/expect-ignore',[('Content-Length','4'),('Expect','100-continue')]))
      time.sleep(.05)
      for sock in held:sock.close()
      time.sleep(.2)
      if label=='native':assert len(list(Path('/proc/'+str(process.pid)+'/fd').iterdir()))==5,'Continue cancellation leaked FDs'
      results.append({'variant':label,'case':'continue-cancel-cleanup','values':True})
      # Local OPTIONS must still work when the configured origin cannot connect.
      unused=socket.socket();unused.bind(('127.0.0.1',0));unused_port=unused.getsockname()[1]
      # Keep the port bound but not listening: connections are deterministically refused.
      dead_config=json.loads(json.dumps(config));server=dead_config['apps']['http']['servers']['bench'];server['listen']=['127.0.0.1:29382'];server['routes'][0]['handle'][0]['upstreams'][0]['dial']='127.0.0.1:'+str(unused_port);dead_path=folder/'dead-origin.json';dead_path.write_text(json.dumps(dead_config))
      command=[native,'29382','127.0.0.1',str(unused_port)] if label=='native' else [args[0],'run','--config',str(dead_path)]
      with (output/(label+'-dead-origin.log')).open('w') as dead_log:
       dead_process=subprocess.Popen(command,stdout=dead_log,stderr=dead_log,env=dict(os.environ,ASAN_OPTIONS='detect_leaks=1:abort_on_error=1',XDG_CONFIG_HOME=str(folder/'dead-config'),XDG_DATA_HOME=str(folder/'dead-data')))
       try:
        time.sleep(.4);assert dead_process.poll() is None
        if label=='native':
         idle=[socket.create_connection(('127.0.0.1',29382),timeout=5) for _ in range(64)]
         for sock in idle:sock.close()
         time.sleep(.15);assert len(list(Path('/proc/'+str(dead_process.pid)+'/fd').iterdir()))==5,'Idle disconnect leaked FDs'
        c=socket.create_connection(('127.0.0.1',29382),timeout=5);file=c.makefile('rb')
        if label=='native':
         time.sleep(.05);assert len(list(Path('/proc/'+str(dead_process.pid)+'/fd').iterdir()))==6,'Idle client opened an origin FD'
        c.sendall(make('OPTIONS','*',[('Content-Length','4')],b'data'));status,headers,data=wire_response(file);assert status==200 and not data
        c.sendall(make('GET','/origin-refused'));status,headers,data=wire_response(file);assert status==502;file.close();c.close()
        results.append({'variant':label,'case':'options-with-dead-origin','values':[200,502]})
       finally:
        dead_process.terminate();dead_code=dead_process.wait(timeout=8);unused.close()
       if label=='native':assert dead_code==0 and not (output/(label+'-dead-origin.log')).read_text()

     if label=='native':
      import concurrent.futures
      time.sleep(.1);baseline=len(list(Path('/proc/'+str(process.pid)+'/fd').iterdir()))
      def stream(index):
       conn=http.client.HTTPConnection('127.0.0.1',29380,timeout=15);conn.request('GET','/large',headers={'Accept-Encoding':'identity'});answer=conn.getresponse();data=answer.read();conn.close();assert answer.status==200 and data==bytes(range(256))*512;return len(data)
      with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:sizes=list(pool.map(stream,range(48)))
      time.sleep(.2);after=len(list(Path('/proc/'+str(process.pid)+'/fd').iterdir()));assert after<=baseline,(baseline,after);results.append({'variant':label,'case':'concurrent-streaming','clients':48,'bytes':sum(sizes),'fd_before':baseline,'fd_after':after})

    finally:
     process.terminate()
     try:code=process.wait(timeout=8)
     except subprocess.TimeoutExpired:process.kill();code=process.wait()
   if label=='native':assert code==0 and not log_path.read_text(),log_path.read_text()
finally:origin.shutdown();origin.server_close()
(output/'results.json').write_text(json.dumps(results,indent=2));comparisons=[]
for name in [x[0] for x in cases]+['pipeline-head-keepalive','pipeline-201','upgrade-echo','stream-header-before-body']+(['fragmented-header-body-pipeline','fixed-headers-wait-for-body','continue-wire-order','large-local-continue-order','continue-cancel-cleanup','options-with-dead-origin'] if policy_enabled else []):
 rows={r['variant']:r for r in results if r['case']==name};a=rows['caddy'];b=rows['native'];comparisons.append({'case':name,'equal_status':a.get('status')==b.get('status'),'equal_version':a.get('version')==b.get('version'),'equal_payload':a.get('payload')==b.get('payload'),'equal_pipeline':a.get('values')==b.get('values'),'error':b.get('error')})
(output/'summary.json').write_text(json.dumps(comparisons,indent=2));passed=all(x['equal_status'] and x['equal_version'] and x['equal_payload'] and x['equal_pipeline'] and not x['error'] for x in comparisons);(output/'terminal.json').write_text(json.dumps({'complete':True,'native_exit_code':code,'sanitizer_output':False,'cases':len(comparisons),'all_checks_passed':passed}));print(json.dumps(comparisons,indent=2));assert passed,'Differential comparison failed'
