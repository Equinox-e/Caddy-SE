"""Apply the Unix backend transport on top of Caddy SE's pinned single-process Rust sources."""
from pathlib import Path
import hashlib,sys
d=Path('src')
if not __debug__:raise SystemExit("run without -O")
def one(s,a,b):
    if s.count(a)!=1:raise RuntimeError(('source mismatch',a,s.count(a)))
    return s.replace(a,b)
def original(fn):
    p=d/fn
    return p.read_text(encoding="utf-8")
out={}
for fn in ['lib.rs','main.rs']:
    s=original(fn)
    a=s.index('#[derive(Clone, Copy)]\nstruct Endpoint(SocketAddrV4);')
    b=s.index('impl Service<Uri> for Endpoint {',a)
    s=s[:a]+'''mod origin_io;
use origin_io::{OriginAddr, OriginIo};

#[derive(Clone)]
struct Endpoint(OriginAddr);

impl Endpoint {
    async fn connect(address: OriginAddr) -> io::Result<OriginIo> {
        OriginIo::dial(address).await
    }
}

'''+s[b:]
    s=one(s,'type Response = TokioIo<TcpStream>;', 'type Response = TokioIo<OriginIo>;')
    s=one(s,'let address = self.0;', 'let address = self.0.clone();')
    s=one(s,'.build(Endpoint(gateway_addr))','.build(Endpoint(gateway_addr.into()))')
    s=one(s,'fn upstream(address: SocketAddrV4,','fn upstream(address: impl Into<OriginAddr>,')
    s=one(s,'    let client = if h2 && direct {','''    let address = address.into();
    let authority = address.to_string().parse()?;
    let client = if h2 && direct {''')
    s=one(s,'        authority: address.to_string().parse()?,','        authority,')
    for key in ['-xhttp','-grpc']:
        s=one(s,'loopback_socket(get("'+key+'")?)?', 'OriginAddr::parse(get("'+key+'")?)?')
    out[fn]=s
s=original('direct.rs')
s=one(s,'use std::net::SocketAddrV4;', 'use crate::origin_io::{OriginAddr, OriginIo};')
s=one(s,'use tokio::net::TcpStream;', '#[cfg(test)]\nuse tokio::net::TcpStream;')
s=one(s,'    address: SocketAddrV4,\n','    address: OriginAddr,\n')
s=one(s,'    pub fn new(address: SocketAddrV4, eager_upload: bool) -> Self {','''    pub fn new(address: impl Into<OriginAddr>, eager_upload: bool) -> Self {
        let address = address.into();''')
s=s.replace('PacketHttp1::new(address,','PacketHttp1::new(address.clone(),')
s=one(s,'Endpoint::connect(self.address).await?', 'Endpoint::connect(self.address.clone()).await?')
s=one(s,'    fn new(address: SocketAddrV4, skip_h2_ready: bool) -> Self {','''    fn new(address: impl Into<OriginAddr>, skip_h2_ready: bool) -> Self {
        let address = address.into();
        let authority = address.to_string().parse().expect("valid local authority");''')
s=one(s,'authority: address.to_string().parse().expect("valid IPv4 endpoint"),','authority,')
s=s.replace('Connection<TcpStream, Bytes>','Connection<OriginIo, Bytes>')
s=one(s,'let socket = TcpStream::connect(address).await.unwrap();','let socket = OriginIo::Tcp(TcpStream::connect(address).await.unwrap());')
out['direct.rs']=s
s=original('packet_origin.rs')
s=one(s,'use tokio::net::TcpStream;', 'use crate::origin_io::{OriginAddr, OriginIo};')
s=one(s,'use std::net::SocketAddrV4;', '#[cfg(test)]\nuse std::net::SocketAddrV4;')
s=one(s,'    address: SocketAddrV4,\n','    address: OriginAddr,\n')
s=one(s,'Connection<TokioIo<TcpStream>, PacketBody>', 'Connection<TokioIo<OriginIo>, PacketBody>')
s=one(s,'pub(crate) fn new(address: SocketAddrV4) -> Arc<Self> {','''pub(crate) fn new(address: impl Into<OriginAddr>) -> Arc<Self> {
        let address = address.into();''')
s=one(s,'Endpoint::connect(self.address).await?', 'Endpoint::connect(self.address.clone()).await?')
out['packet_origin.rs']=s
for fn,s in out.items():
    (d/fn).write_bytes(s.encode())
    print(fn,hashlib.sha256(s.encode()).hexdigest())

