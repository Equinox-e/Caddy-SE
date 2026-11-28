# Copyright 2026 Bedolaga-Caddy contributors. SPDX-License-Identifier: Apache-2.0
"""Real TLS regression: forward a paused fixed-length origin without a minimum block."""
from contextlib import ExitStack
from hashlib import sha256
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import argparse,json,os,socket,ssl,subprocess,tempfile,threading,time


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('worker',type=Path)
    parser.add_argument('--case',choices=('headers','small','large-first','large-mid'))
    args=parser.parse_args()
    worker=args.worker.resolve(strict=True)
    body=bytes(range(251))*(2*1024*1024//251+1)
    body=body[:2*1024*1024]
    cases={'headers':(len(body),0),'small':(32768,4096),'large-first':(len(body),4096),'large-mid':(len(body),128*1024+4096)}
    if args.case:cases={args.case:cases[args.case]}
    release=threading.Event()
    class Origin(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def log_message(self,*unused):pass
        def do_GET(self):
            size,prefix=map(int,self.path[1:].split('/'))
            assert (size,prefix) in cases.values()
            current_body=body[:size]
            self.send_response(200)
            self.send_header('Content-Length',str(len(current_body)))
            self.end_headers()
            self.wfile.write(current_body[:prefix]);self.wfile.flush()
            if not release.wait(5):
                self.close_connection=True
                return
            try:self.wfile.write(memoryview(current_body)[prefix:])
            except (BrokenPipeError,ConnectionResetError):self.close_connection=True
    def stop(process):
        if process.poll() is None:
            process.terminate()
            try:process.wait(timeout=5)
            except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)
    with ExitStack() as stack:
        folder=Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='native-origin-pause-')))
        cert,key=folder/'cert.pem',folder/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256',
                        '-nodes','-keyout',str(key),'-out',str(cert),'-days','1','-subj','/CN=127.0.0.1',
                        '-addext','subjectAltName=IP:127.0.0.1'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        origin=stack.enter_context(ThreadingHTTPServer(('127.0.0.1',0),Origin))
        threading.Thread(target=origin.serve_forever,daemon=True).start();stack.callback(origin.shutdown)
        listener=stack.enter_context(socket.create_server(('127.0.0.1',0)))
        port=listener.getsockname()[1];fd=listener.fileno()
        log=stack.enter_context((folder/'worker.log').open('wb'))
        process=subprocess.Popen([str(worker),'--tls-fd',str(fd),'127.0.0.1',str(origin.server_port),str(cert),str(key)],
                                 pass_fds=(fd,),stdout=log,stderr=log)
        stack.callback(stop,process);listener.close()
        context=ssl.create_default_context(cafile=str(cert))
        context.minimum_version=context.maximum_version=ssl.TLSVersion.TLSv1_3
        context.set_alpn_protocols(['http/1.1'])
        client=None
        for _ in range(100):
            assert process.poll() is None,(process.returncode,(folder/'worker.log').read_text())
            try:
                client=HTTPSConnection('127.0.0.1',port,context=context,timeout=2)
                client.connect();break
            except ConnectionRefusedError:
                if client:client.close()
                time.sleep(.02)
        else:raise RuntimeError('worker did not accept TLS')
        try:
            assert client.sock.version()=='TLSv1.3' and client.sock.selected_alpn_protocol()=='http/1.1'
            for case,(size,prefix) in cases.items():
                current_body=body[:size]
                expected=sha256(current_body).hexdigest()
                release.clear()
                client.request('GET',f'/{size}/{prefix}')
                try:
                    with client.getresponse() as response:
                        assert response.status==200 and response.length==size
                        received=response.read(prefix)
                        assert received==current_body[:prefix]
                        release.set()
                        digest=sha256(received)
                        while block:=response.read(65536):digest.update(block)
                        assert digest.hexdigest()==expected
                finally:release.set()
                print(json.dumps({'paused_origin_prefix_passed':True,'prefix_bytes':prefix,'body_bytes':size,'case':case,'sha256':expected}),flush=True)
            assert process.poll() is None
        finally:
            release.set();client.close()
    print('first_and_mid_response_pause_keepalive_passed=true')

if __name__=='__main__':main()
