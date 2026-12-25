from pathlib import Path
src=Path('src/main.rs').read_text()
a=src.index('#[tokio::main(')
b=src.index('    let get = |key|',a)
c=src.index('    let listener = TcpListener::bind(loopback_socket',b)
e=src.index('        if socket.set_nodelay',c)
f=src.index('\nasync fn serve_hyper',e)
loop=src[e:f]
assert loop.count('tokio::spawn(async move {')==1
loop=loop.replace('tokio::spawn(async move {','tasks.spawn(async move {')
p=loop.rindex('\n    }')
loop=loop[:p]+'''
    }
    while tasks.join_next().await.is_some() {}
    Ok(())
}
'''
lib=src[:a]+Path('src/embed.rs').read_text()+'''
async fn run_embedded(options:HashMap<String,String>, mut sockets:mpsc::Receiver<OwnedFd>,
    ready:std::sync::mpsc::SyncSender<()>) -> Result<(),Box<dyn Error>> {
'''+src[b:c]+'''
    let mut tasks=tokio::task::JoinSet::new();
    if ready.send(()).is_err(){return Ok(())}
    loop {
        let fd=tokio::select! {
            item=sockets.recv()=>match item {Some(v)=>v,None=>break},
            _=tasks.join_next(), if !tasks.is_empty()=>continue,
        };
        let stream=std::net::TcpStream::from(fd);
        if stream.set_nonblocking(true).is_err(){continue}
        let Ok(socket)=TcpStream::from_std(stream) else { continue };
'''+loop+src[f:]
Path('src/lib.rs').write_text(lib)
with open('Cargo.toml','a') as out:
    out.write('\n[lib]\nname = "se_xhttp"\ncrate-type = ["staticlib"]\n')
