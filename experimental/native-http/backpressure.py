"""Research payload/ownership stress for the native HTTP engine, on idle Linux."""
from pathlib import Path
import argparse,concurrent.futures,hashlib,http.client,http.server,json,os,socket,subprocess,threading,time

parser=argparse.ArgumentParser()
parser.add_argument('--native',required=True)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args();args.output.mkdir(exist_ok=False)
download_size=8*1024*1024;upload_size=2*1024*1024
chunk=b'b'*65536;upload_chunk=b'u'*8192
digest=hashlib.sha256(b'u'*upload_size).hexdigest().encode()
class Origin(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*args):pass
    def do_GET(self):
        self.send_response(200);self.send_header('Content-Length',str(download_size));self.end_headers()
        for _ in range(download_size//len(chunk)):self.wfile.write(chunk)
    def do_POST(self):
        assert int(self.headers['Content-Length'])==upload_size
        remaining=upload_size;h=hashlib.sha256()
        while remaining:
            data=self.rfile.read(min(8192,remaining));assert data
            h.update(data);remaining-=len(data);time.sleep(.0005)
        body=h.hexdigest().encode();self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
origin=http.server.ThreadingHTTPServer(('127.0.0.1',29481),Origin)
threading.Thread(target=origin.serve_forever,daemon=True).start()
log=(args.output/'native.log').open('w')
process=subprocess.Popen([args.native,'29480','127.0.0.1','29481'],stdout=log,stderr=subprocess.STDOUT,env={**os.environ,'ASAN_OPTIONS':'detect_leaks=1:abort_on_error=1'})
try:
    for _ in range(100):
        assert process.poll() is None
        try:
            with socket.create_connection(('127.0.0.1',29480),timeout=.1):break
        except OSError:time.sleep(.05)
    time.sleep(.1)
    baseline=len(list(Path(f'/proc/{process.pid}/fd').iterdir()))
    def connect():
        s=socket.create_connection(('127.0.0.1',29480),timeout=20)
        s.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,65536)
        return s
    def download(_):
        with connect() as s:
            s.sendall(b'GET / HTTP/1.1\r\nHost: research.invalid\r\nConnection: close\r\n\r\n')
            # Let the origin exceed the frontend send queue before reading.
            time.sleep(.5);r=http.client.HTTPResponse(s);r.begin();assert r.status==200
            received=0
            while data:=r.read(65536):
                assert data==b'b'*len(data);received+=len(data);time.sleep(.0002)
            assert received==download_size
            return received
    def upload(_):
        with connect() as s:
            s.sendall(f'POST / HTTP/1.1\r\nHost: research.invalid\r\nContent-Length: {upload_size}\r\nConnection: close\r\n\r\n'.encode())
            for _ in range(upload_size//len(upload_chunk)):s.sendall(upload_chunk)
            r=http.client.HTTPResponse(s);r.begin();assert r.status==200 and r.read()==digest
            return upload_size
    totals=[]
    for round_number in range(2):
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
            futures=[pool.submit(download,i) for i in range(8)]+[pool.submit(upload,i) for i in range(8)]
            totals.append(sum(f.result(timeout=60) for f in futures))
        for _ in range(100):
            after=len(list(Path(f'/proc/{process.pid}/fd').iterdir()))
            if after==baseline:break
            time.sleep(.05)
        assert after==baseline,(baseline,after)
    process.terminate();code=process.wait(timeout=10);log.close()
    text=(args.output/'native.log').read_text();assert code==0 and not text,(code,text)
    result={'complete':True,'rounds':2,'concurrent_downloads':8,'concurrent_uploads':8,'round_bytes':totals,'total_bytes':sum(totals),'fd_before':baseline,'fd_after':after,'native_exit_code':code,'sanitizer_output':False}
    (args.output/'terminal.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))
finally:
    if process.poll() is None:process.terminate();process.wait(timeout=10)
    if not log.closed:log.close()
    origin.shutdown();origin.server_close()
