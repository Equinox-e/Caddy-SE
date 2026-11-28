"""Native frontend borrowed-backend/plan ownership checks; no load score."""
from pathlib import Path
import argparse,array,hashlib,json,os,socket,ssl,subprocess,tempfile,threading,time
p=argparse.ArgumentParser();p.add_argument('--router',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args();a.output.mkdir(exist_ok=False)
def hello(host):
 incoming,outgoing=ssl.MemoryBIO(),ssl.MemoryBIO();c=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);c.check_hostname=False;c.verify_mode=ssl.CERT_NONE;s=c.wrap_bio(incoming,outgoing,server_hostname=host)
 try:s.do_handshake()
 except ssl.SSLWantReadError:pass
 return outgoing.read()
def exact(s,n):
 b=b''
 while len(b)<n:v=s.recv(n-len(b));assert v;b+=v
 return b

def expect_stream(sock, expected):
 received=0
 digest=hashlib.sha256()
 while chunk:=sock.recv(65536):
  received+=len(chunk)
  assert received<=len(expected)
  digest.update(chunk)
 assert received==len(expected) and digest.digest()==hashlib.sha256(expected).digest()

packets={host:hello(host) for host in ('handoff.invalid','relay.invalid')}
upload=bytes(range(256))*24576
download=bytes(reversed(range(256)))*24576
with tempfile.TemporaryDirectory(prefix='bedolaga-vpn-fronttest-') as temporary:
 root=Path(temporary);root.chmod(0o700);marker=root/'xray.json';marker.write_text('borrowed-backend-marker');broker=socket.socket(socket.AF_UNIX,socket.SOCK_SEQPACKET);broker.bind(str(root/'24144.sock'));(root/'24144.sock').chmod(0o600);broker.listen();broker.settimeout(.1)
 upstream=socket.socket();upstream.bind(('127.0.0.1',0));upstream.listen();upstream.settimeout(.1);up_port=upstream.getsockname()[1]
 stop=threading.Event();errors=[];counts={'handoff':0,'relay':0}
 def receive():
  while not stop.is_set():
   try:c,_=broker.accept()
   except socket.timeout:continue
   except OSError:break
   try:
    with c:
     msg,anc,_,_=c.recvmsg(1,socket.CMSG_SPACE(4));assert msg==b'\x01';fds=array.array('i')
     for level,kind,data in anc:
      if level==socket.SOL_SOCKET and kind==socket.SCM_RIGHTS:fds.frombytes(data[:4])
     assert len(fds)==1
     with socket.socket(fileno=fds[0]) as s:s.settimeout(3);payload=exact(s,len(packets['handoff.invalid']));assert payload==packets['handoff.invalid'];s.sendall(b'handoff-pass')
     counts['handoff']+=1
   except BaseException as e:errors.append(repr(e))
 def relay():
  while not stop.is_set():
   try:s,_=upstream.accept()
   except socket.timeout:continue
   except OSError:break
   try:
    with s:
     s.settimeout(3)
     assert exact(s,len(packets['relay.invalid']))==packets['relay.invalid']
     if counts['relay']==0:
      counts['relay']+=1
      s.sendall(b'relay-pass')
     else:
      time.sleep(.08)
      expect_stream(s,upload)
      s.sendall(download)
      counts['relay']+=1
      s.shutdown(socket.SHUT_WR)
   except BaseException as e:errors.append(repr(e))
 threads=[threading.Thread(target=f,daemon=True) for f in (receive,relay)]
 for t in threads:t.start()
 listener=socket.socket();listener.bind(('127.0.0.1',0));listener.listen();port=listener.getsockname()[1];fd=listener.fileno();plan=root/'front.routes';plan.write_text(f'BDFR3 {os.getpid()} 3000000000 3\nH\t24144\thandoff.invalid\nT\t{up_port}\trelay.invalid\t127.0.0.1\n');plan.chmod(0o600)
 identities={name:(root/name).stat().st_ino for name in ('front.routes','24144.sock','xray.json')};log=(a.output/'router.log').open('w');process=None
 try:
  process=subprocess.Popen([a.router,str(fd),str(plan),str(root),'--frontend-only'],pass_fds=(fd,),stdout=log,stderr=subprocess.STDOUT)
  listener.close()
  for host,expected in [('handoff.invalid',b'handoff-pass'),('relay.invalid',b'relay-pass')]:
   with socket.create_connection(('127.0.0.1',port),timeout=3) as s:
    packet=packets[host]
    s.sendall(packet[:3])
    time.sleep(.02)
    s.sendall(packet[3:])
    assert exact(s,len(expected))==expected
  with socket.create_connection(('127.0.0.1',port),timeout=3) as s:
   s.sendall(packets['relay.invalid'])
   s.sendall(upload)
   s.shutdown(socket.SHUT_WR)
   time.sleep(.16)
   expect_stream(s,download)
  child_ids=set()
  for p in Path(f'/proc/{process.pid}/task').glob('*/children'):child_ids.update(p.read_text().split())
  assert not child_ids,'frontend spawned a backend'
  process.terminate();assert process.wait(timeout=10)==0
  for name,inode in identities.items():assert (root/name).stat().st_ino==inode
  assert counts=={'handoff':1,'relay':2} and not errors,(counts,errors)
  terminal={'complete':True,'router_sha256':hashlib.sha256(Path(a.router).read_bytes()).hexdigest(),'no_backend_spawned':True,'borrowed_files_and_sockets_preserved':True,'counts':counts,'performance_qualified':False}
 except BaseException as e:terminal={'complete':False,'error':repr(e),'counts':counts,'errors':errors};raise
 finally:
  if process is not None and process.poll() is None:process.terminate();process.wait(timeout=10)
  listener.close();log.close();stop.set();broker.close();upstream.close()
  for t in threads:t.join(timeout=5)
  (a.output/'terminal.json').write_text(json.dumps(terminal,indent=2));print(json.dumps(terminal))
