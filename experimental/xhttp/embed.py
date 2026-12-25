from pathlib import Path
src=Path('src/main.rs').read_text()
a=src.index('#[tokio::main(')
b=src.index('    let get = |key|',a)
c=src.index('    let listener = TcpListener::bind(loopback_socket',b)
e=src.index('        if socket.set_nodelay',c)
f=src.index('\nasync fn serve_hyper',e)
loop=src[e:f]
assert loop.count('let router = router.clone();') == 1
loop=loop.replace('let router = router.clone();','''let Ok(session) = ConnectionRouter::new(router.clone(), &socket, tls.is_some()) else { continue };
        let router = Arc::new(session);''')
assert loop.count('tokio::spawn(async move {')==1
loop=loop.replace('tokio::spawn(async move {','''let tls=tls.clone();
        tasks.spawn(async move {
            let secure=tls.is_some();
            let socket=match tls {
                None=>se_tls::Wire::Raw(socket),
                Some(acceptor)=>{
                    let stream=se_tls::Prefix{socket,ahead};
                    let Ok(Ok(s))=tokio::time::timeout(Duration::from_secs(8),acceptor.accept(stream)).await else{return};
                    if s.get_ref().1.alpn_protocol()!=Some(b"h2".as_slice()){return}
                    se_tls::Wire::Secure(Box::new(s))
                }
            };''')
loop=loop.replace('if h2 {','if secure && !h2 {return;} if h2 {')
assert 'secure && !h2' in loop
front=Path('src/front.rs')
s=front.read_text()
assert s.count('socket: TcpStream')==2
s=s.replace('socket: TcpStream','socket: crate::se_tls::Wire')
assert s.count('Arc<Router>') == 2
s=s.replace('Arc<Router>', 'Arc<crate::ConnectionRouter>')
front.write_text(s)
p=loop.rindex('\n    }')
loop=loop[:p]+'''
    }
    while tasks.join_next().await.is_some() {}
    Ok(())
}
'''
lib=src[:a]+Path('src/embed.rs').read_text()+'''
async fn run_embedded(options:HashMap<String,String>, mut sockets:mpsc::Receiver<(OwnedFd,Bytes)>,
    ready:std::sync::mpsc::SyncSender<()>) -> Result<(),Box<dyn Error>> {
'''+src[b:c]+'''
    let tls=if get("-certificate")?.is_empty() {None} else {
        Some(se_tls::acceptor(get("-certificate")?,get("-key")?)?)
    };
    let mut tasks=tokio::task::JoinSet::new();
    if ready.send(()).is_err(){return Ok(())}
    loop {
        let (fd,ahead)=tokio::select! {
            item=sockets.recv()=>match item {Some(v)=>v,None=>break},
            _=tasks.join_next(), if !tasks.is_empty()=>continue,
        };
        let stream=std::net::TcpStream::from(fd);
        if stream.set_nonblocking(true).is_err(){continue}
        let Ok(socket)=TcpStream::from_std(stream) else { continue };
'''+loop+src[f:]
# The standalone router keeps its own loopback-only protocol. For the
# embedded transport, pass connection identity through every request path.
for old,new,count in [
    ('router: Arc<Router>', 'router: Arc<ConnectionRouter>', 2),
    ('router: &Router,', 'router: &ConnectionRouter,', 1),
    ('headers.insert("x-forwarded-for", HeaderValue::from_static("127.0.0.1"));',
     'headers.remove("x-real-ip"); headers.insert("x-forwarded-for", router.peer.clone());', 1),
    ('headers.insert("x-forwarded-proto", HeaderValue::from_static("http"));',
     'headers.insert("x-forwarded-proto", router.scheme.clone());', 1),
]:
    assert lib.count(old)==count, old
    lib=lib.replace(old,new)
Path('src/lib.rs').write_text(lib)
with open('Cargo.toml','a') as out:
    out.write('\n[lib]\nname = "se_xhttp"\ncrate-type = ["staticlib"]\n')
