"""Research listener ownership/IPv4/IPv6 checks; not a throughput benchmark."""
from pathlib import Path
import argparse,hashlib,http.client,http.server,json,os,socket,subprocess,threading,time

p=argparse.ArgumentParser();p.add_argument('--native',required=True);p.add_argument('--output',type=Path,required=True);a=p.parse_args()
a.output.mkdir(exist_ok=False);rows=[]
class Origin(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*args):pass
    def do_GET(self):
        body=json.dumps({'path':self.path,'xff':self.headers.get('X-Forwarded-For'),'host':self.headers.get('X-Forwarded-Host'),'proto':self.headers.get('X-Forwarded-Proto')},sort_keys=True).encode()
        self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
origin=http.server.ThreadingHTTPServer(('127.0.0.1',0),Origin);thread=threading.Thread(target=origin.serve_forever,daemon=True);thread.start();upstream=str(origin.server_port)
environment={**os.environ,'ASAN_OPTIONS':'detect_leaks=1:abort_on_error=1'}
try:
    for name,family,address,clients in [('v4',socket.AF_INET,'127.0.0.1',[('127.0.0.1','127.0.0.1')]),('v6',socket.AF_INET6,'::1',[('::1','::1')]),('dual',socket.AF_INET6,'::',[('127.0.0.1','127.0.0.1'),('::1','::1')])]:
        listener=socket.socket(family,socket.SOCK_STREAM)
        listener.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        if family==socket.AF_INET6:listener.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,0 if name=='dual' else 1)
        listener.bind((address,0));listener.listen(31);port=listener.getsockname()[1];fd=listener.fileno();inode=os.readlink(f'/proc/self/fd/{fd}')
        log=(a.output/(name+'.log')).open('w');process=None
        try:
            process=subprocess.Popen([a.native,'--listen-fd',str(fd),'127.0.0.1',upstream],pass_fds=(fd,),stdout=log,stderr=subprocess.STDOUT,env=environment)
            listener.close()
            for _ in range(100):
                assert process.poll() is None
                try:
                    info=Path(f'/proc/{process.pid}/fdinfo/{fd}').read_text();flags=int(next(x.split()[1] for x in info.splitlines() if x.startswith('flags:')),8)
                    if flags & os.O_NONBLOCK and flags & os.O_CLOEXEC:break
                except FileNotFoundError:pass
                time.sleep(.02)
            else:raise AssertionError('listener flags not set')
            assert os.readlink(f'/proc/{process.pid}/fd/{fd}')==inode
            for client,expected_ip in clients:
                conn=http.client.HTTPConnection(client,port,timeout=5)
                try:
                    # Two requests on the inherited listener verify forwarding
                    # and keep-alive without relying on a readiness-only dial.
                    for number in range(2):
                        conn.request('GET','/escaped%2Fpath?q=1',headers={'Host':'handoff.invalid','X-Forwarded-For':'untrusted.invalid','X-Forwarded-Proto':'https','X-Forwarded-Host':'untrusted.invalid'})
                        reply=conn.getresponse();body=reply.read();expected={'path':'/escaped%2Fpath?q=1','xff':expected_ip,'host':'handoff.invalid','proto':'http'}
                        assert reply.status==200 and json.loads(body)==expected,(name,client,reply.status,body)
                        rows.append({'case':name,'client':client,'request':number,'listener_inode_preserved':True,'listener_nonblock_cloexec':True,'status':reply.status,'forwarded_ip':expected_ip})
                finally:conn.close()
        finally:
            listener.close()
            if process is not None:
                process.terminate();code=process.wait(timeout=10);assert code==0
            log.close()
        assert not (a.output/(name+'.log')).read_text()
        # With the parent copy already closed, shutdown releases the binding.
        check=socket.socket(family,socket.SOCK_STREAM);check.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        try:check.bind((address,port))
        finally:check.close()
    def reject(name,args,passed=()):
        run=subprocess.run([a.native,*args],pass_fds=passed,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=environment,timeout=10)
        assert run.returncode==2 and b'AddressSanitizer' not in run.stderr,(name,run.returncode,run.stderr)
        rows.append({'case':name,'exit_code':2})
    for name,kind in [('udp',socket.SOCK_DGRAM),('tcp-not-listening',socket.SOCK_STREAM)]:
        with socket.socket(socket.AF_INET,kind) as s:reject(name,['--listen-fd',str(s.fileno()),'127.0.0.1',upstream],(s.fileno(),))
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as s:reject('unix',['--listen-fd',str(s.fileno()),'127.0.0.1',upstream],(s.fileno(),))
    for fd in ('-1','+1',' 1','1x','2147483648','999999999999999999999'):
        reject('invalid-fd-'+fd,['--listen-fd',fd,'127.0.0.1',upstream])
    reject('closed-fd',['--listen-fd','9999','127.0.0.1',upstream])
    terminal={'complete':True,'native_sha256':hashlib.sha256(Path(a.native).read_bytes()).hexdigest(),'rows':rows,'successful_requests':8,'rejected_descriptors':10,'sanitizer_output':False,'parent_listener_closed_before_requests':True,'shutdown_bindings_released':True,'performance_qualified':False}
except BaseException as e:terminal={'complete':False,'error':repr(e),'rows':rows};raise
finally:
    origin.shutdown();origin.server_close();thread.join(timeout=5)
    (a.output/'terminal.json').write_text(json.dumps(terminal,indent=2)+'\n');print(json.dumps(terminal))
