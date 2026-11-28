"""Verify byte-exact HTTP/2 streaming while a TLS client stops reading."""

from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
import hashlib,json,socket,ssl,struct,sys,tempfile,threading,time
import importlib.util
spec = importlib.util.spec_from_file_location(
    "managed_helpers", Path(__file__).with_name("managed-smoke.py"))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
TOTAL=32*1024**2
BLOCK=16384
PATTERN=bytes(range(256))*64
def body_block(i):return struct.pack("!Q",i)+PATTERN[8:]
def slow_connect(port,cert,server_name="127.0.0.1",timeout=4):
    ctx=ssl.create_default_context(cafile=str(cert));ctx.set_alpn_protocols(["h2"])
    tcp=socket.socket();tcp.settimeout(timeout);tcp.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,65536)
    try:
        tcp.connect(("127.0.0.1",port))
        return ctx.wrap_socket(tcp,server_hostname=server_name)
    except BaseException:
        tcp.close();raise
m.connect=slow_connect
def main(binary):
    finished=threading.Event()
    class Origin(BaseHTTPRequestHandler):
        protocol_version="HTTP/1.1"
        def log_message(self,*args):pass
        def do_GET(self):
            large=self.path=="/bulk"
            self.send_response(200);self.send_header("Content-Length",str(TOTAL if large else 5));self.end_headers()
            if not large:
                self.wfile.write(b"after");return
            self.connection.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,16384)
            try:
                for i in range(TOTAL//BLOCK):self.wfile.write(body_block(i))
                finished.set()
            except OSError:pass
    with ExitStack() as stack:
        directory=Path(stack.enter_context(tempfile.TemporaryDirectory()))
        cert,key=m.certificate(directory,1)
        origin=stack.enter_context(ThreadingHTTPServer(("127.0.0.1",0),Origin))
        threading.Thread(target=origin.serve_forever,daemon=True).start();stack.callback(origin.shutdown)
        listener=stack.enter_context(socket.create_server(("127.0.0.1",0)));port=listener.getsockname()[1]
        worker,control=m.start(stack,binary,listener,origin.server_port,cert,key)
        m.command(control,b"A")
        client=m.client(stack,port,cert,window=64*1024**2)
        client.sendall(m.frame(8,0,0,struct.pack("!I",64*1024**2)))
        assert client.version()=="TLSv1.3"
        cipher=client.cipher()[0];receive_buffer=client.getsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF)
        m.send_request(client,port,1,b"/bulk")
        digest=hashlib.sha256();received=0;ended=False;frames=0
        while not received:
            kind,flags,stream,payload=m.read_frame(client)
            if kind==0 and stream==1:
                digest.update(payload);received+=len(payload);ended=bool(flags&1);frames+=1
        assert received<TOTAL and not ended
        paused=time.monotonic();time.sleep(1);pause=time.monotonic()-paused
        assert not finished.is_set(),"origin finished despite unread 32 MiB TLS stream"
        while not ended:
            kind,flags,stream,payload=m.read_frame(client)
            if kind==0 and stream==1:
                digest.update(payload);received+=len(payload);ended=bool(flags&1);frames+=1
                assert received<=TOTAL
        expected=hashlib.sha256()
        for i in range(TOTAL//BLOCK):expected.update(body_block(i))
        assert received==TOTAL and digest.digest()==expected.digest()
        assert finished.wait(2)
        m.send_request(client,port,3,b"/after")
        assert m.read_body(client,3)==b"after"
        m.command(control,b"D")
        goaway=False
        for _ in range(64):
            kind,_,stream,payload=m.read_frame(client)
            if kind==7:
                assert stream==0;goaway=True;break
        assert goaway
        client.close()
        assert worker.wait(timeout=4)==0
        print(json.dumps({"tls_pressure_stream":{"binary":Path(binary).name,"bytes":received,
            "sha256":digest.hexdigest(),"unique_indexed_blocks":TOTAL//BLOCK,
            "client_paused_seconds":pause,"receive_buffer":receive_buffer,"h2_stream_window":64*1024**2,
            "h2_connection_credit":65535+80*1024**2,"origin_backpressured":True,
            "same_connection_after_pressure":True,"goaway":True,"frames":frames,"tls_cipher":cipher}}),flush=True)
if __name__=="__main__":main(str(Path(sys.argv[1]).resolve()))
