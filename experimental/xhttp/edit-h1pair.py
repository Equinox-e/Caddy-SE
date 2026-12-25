from pathlib import Path
import sys,difflib
root,out=map(Path,sys.argv[1:])
diff=[]
def load(name):
 global path,old,s
 path=root/'src'/name
 old=s=path.read_text()
def replace(a,b):
 global s
 assert s.count(a)==1,(a,s.count(a))
 s=s.replace(a,b)
def save():
 diff.extend(difflib.unified_diff(old.splitlines(True),s.splitlines(True),'a/src/'+path.name,'b/src/'+path.name))
 path.write_text(s)
 (out.parent/(path.stem+'-final.rs')).write_text(s)
load('direct.rs')
replace('let packet_http1 = self.packet_http1.as_ref().filter(|_| !two_data)', '''static PAIR_H1: LazyLock<bool> = LazyLock::new(||
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_PAIR_H1").is_some_and(|v| v=="1"));
        let packet_http1 = self.packet_http1.as_ref().filter(|_| !two_data || *PAIR_H1)''')
replace('if let Some(http1) = packet_http1.filter(|_| PacketHttp1::accepts(&request, data.len()))','if let Some(http1) = packet_http1.filter(|_| !two_data && PacketHttp1::accepts(&request, data.len()))')
replace('                    let response = request_sender.send_complete_pair(request, first, frame.into_data().unwrap())?;', '''                    let last = frame.into_data().unwrap();
                    if let Some(http1) = packet_http1.filter(|_| PacketHttp1::accepts_pair(&request, &first, &last)) {
                        static HIT: std::sync::Once = std::sync::Once::new();
                        HIT.call_once(|| eprintln!("complete XHTTP pair via packet H1"));
                        let data = PacketHttp1::join(first, last);
                        return http1.send(request, data).await;
                    }
                    let response = request_sender.send_complete_pair(request, first, last)?;''')
replace('    fn accepts(request: &Request<()>, bytes: usize) -> bool {','''    // The caller already classified a numbered POST, observed end of stream,
    // and owns both DATA frames. Never wait here or retry a transmitted POST.
    fn accepts_pair(req: &Request<()>, a: &Bytes, b: &Bytes) -> bool {
        use http::header::{EXPECT, TRAILER, TRANSFER_ENCODING, CONNECTION, UPGRADE};
        let n = a.len() + b.len();
        req.method() == http::Method::POST && n > PACKET_FRAME_LIMIT
            && a.len() <= PACKET_FRAME_LIMIT && b.len() <= PACKET_FRAME_LIMIT
            && [EXPECT, TRAILER, TRANSFER_ENCODING, CONNECTION, UPGRADE].iter()
                .all(|name| !req.headers().contains_key(name))
            && Self::accepts(req, n)
    }

    fn join(first: Bytes, last: Bytes) -> Bytes {
        let mut joined = Vec::with_capacity(first.len() + last.len());
        joined.extend_from_slice(&first);
        joined.extend_from_slice(&last);
        Bytes::from(joined)
    }

    fn accepts(request: &Request<()>, bytes: usize) -> bool {''')
s+="""
#[cfg(test)]
#[test]
fn h1_pair_eligibility() {
    use http::header::*;
    let a=Bytes::from(vec![1; PACKET_FRAME_LIMIT]);
    let b=Bytes::from(vec![2; 110]);
    let mut req=Request::post("http://test.local/p/s/1")
        .header(CONTENT_LENGTH,"16494").body(()).unwrap();
    assert!(PacketHttp1::accepts_pair(&req,&a,&b));
    assert!(!PacketHttp1::accepts_pair(&req,&a,&a));
    for name in [TE,EXPECT,TRAILER,TRANSFER_ENCODING,CONNECTION,UPGRADE] {
        req.headers_mut().insert(name.clone(),HeaderValue::from_static("test"));
        assert!(!PacketHttp1::accepts_pair(&req,&a,&b));
        req.headers_mut().remove(name);
    }
    req.headers_mut().append(CONTENT_LENGTH,HeaderValue::from_static("16494"));
    assert!(!PacketHttp1::accepts_pair(&req,&a,&b));
    let full=PacketHttp1::join(a,b);
    assert_eq!(full.len(),16494);
    assert!(full[..16384].iter().all(|v| *v==1));
    assert!(full[16384..].iter().all(|v| *v==2));
}
"""
# Classify a complete pair before acquiring an H2 peer. A missing frame never waits.
a=s.index('        let peer = match held_peer {\n            Some(peer)')
b=s.index('        static BATCH:',a)
c=s.index('        let (response, mut stream) = request_sender.send_request',b)
peer_block=s[a:b]
assert 'let headers_only' in peer_block and 'let (mut request_sender, driver)' in peer_block
batch=s[b:c].replace('                    let response = request_sender.send_complete_pair', """                    let peer = match held_peer {
                        Some(peer) => peer,
                        None => self.ready(cache).await?,
                    };
                    let (mut request_sender, _) = peer.into_request_parts();
                    let response = request_sender.send_complete_pair""")
s=s[:a]+batch+peer_block+s[c:]
replace('        let first_frame = if two_data {','''        static TURN: LazyLock<u8> = LazyLock::new(|| match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_PAIR_TURN").as_deref() {
            Ok("1")=>1, Ok("2")=>2, _=>0,
        });
        let turn=if two_data { *TURN } else { 0 };
        let deadline=(turn==2).then(||tokio::time::Instant::now()+Duration::from_millis(1));
        let mut yielded=false;
        macro_rules! read_pair_frame {
            ($stage:expr) => {{
                let mut initial=true;
                let next=poll_fn(|cx| {
                    let result=Pin::new(&mut inbound).poll_frame(cx);
                    if initial {
                        initial=false;
                        if result.is_pending(){pair_stat($stage);}
                    }
                    if result.is_pending() && turn==1 && !yielded {
                        yielded=true;
                        cx.waker().wake_by_ref();
                        return Poll::Pending;
                    }
                    if result.is_pending() && turn==2 {return Poll::Pending;}
                    Poll::Ready(result)
                });
                match deadline {
                    Some(end)=>tokio::time::timeout_at(end,next).await.unwrap_or(Poll::Pending),
                    None=>next.await,
                }
            }}
        }
        let first_frame = if two_data {
            pair_stat(0);''')
start=s.index('        let first_frame = if two_data {')
k='poll_fn(|cx| Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))).await'
assert s[start:].count(k)>=2
s=s[:start]+s[start:].replace(k,'read_pair_frame!(1)',1).replace(k,'read_pair_frame!(2)',1)
replace('                    if let Some(http1) = packet_http1.filter(|_| PacketHttp1::accepts_pair','''                    pair_stat(3);
                    if let Some(http1) = packet_http1.filter(|_| PacketHttp1::accepts_pair''')
replace('                        let data = PacketHttp1::join(first, last);','''                        pair_stat(4);
                        let data = PacketHttp1::join(first, last);''')
s+='''
fn pair_stat(index:usize) {
    thread_local! { static COUNTS: std::cell::Cell<[usize;5]> = const { std::cell::Cell::new([0;5]) }; }
    COUNTS.with(|v| {
        let mut a=v.get();
        if index==0 && a[0]!=0 && a[0]%256==0 {
            eprintln!("pair_stats {} {} {} {} {}",a[0],a[1],a[2],a[3],a[4]);
        }
        a[index]+=1;
        v.set(a);
    });
}
'''
key='                Ok(data) => Some(Frame::data(data)),'
replace(key, '''                Ok(mut data) if two_data && data.len() > PACKET_FRAME_LIMIT
                    && data.len() <= 2 * PACKET_FRAME_LIMIT
                    && PacketHttp1::accepts(&request, data.len()) => {
                    let first=data.split_to(PACKET_FRAME_LIMIT);
                    let peer=match held_peer {
                        Some(peer)=>peer,
                        None=>self.ready(cache).await?,
                    };
                    let (mut sender,_)=peer.into_request_parts();
                    let response=sender.send_complete_pair(request,first,data)?;
                    pair_stat(3);
                    pair_stat(4);
                    static HIT: std::sync::Once=std::sync::Once::new();
                    HIT.call_once(|| eprintln!("batched two XHTTP packet DATA"));
                    return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body,None))));
                }
'''+key)
save()
load("front.rs")
replace('    let mut connection = front_builder(precredited).handshake(socket).await?;', '''    static WIDE: std::sync::LazyLock<bool>=std::sync::LazyLock::new(||
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_WIDE").is_some_and(|v| v=="1"));
    let mut builder=front_builder(precredited);
    if precredited && *WIDE {
        builder.max_frame_size(32768);
        static HIT: std::sync::Once=std::sync::Once::new();
        HIT.call_once(|| eprintln!("advertised 32K receive frames"));
    }
    let mut connection=builder.handshake(socket).await?;''')
start=s.index('#[cfg(test)]\n#[tokio::test]\nasync fn initial_stream_credit_is_advertised_only_when_enabled')
end=s.index('pub async fn serve(',start)
test=s[start:end].replace('initial_stream_credit_is_advertised_only_when_enabled','frame_size_wire_setting').replace('let _ = front_builder(enabled).handshake','let mut builder=front_builder(true); if enabled { builder.max_frame_size(32768); } let _ = builder.handshake').replace('s[1] == 4','s[1] == 5').replace('unwrap_or(65535), if enabled { 256 * 1024 } else { 65535 }','unwrap_or(16384), if enabled { 32768 } else { 16384 }')
assert 'unwrap_or(16384)' in test
s=s[:end]+test+s[end:]
save()
out.write_text(''.join(diff))

from pathlib import Path
import sys,difflib
root,out=map(Path,sys.argv[1:])
diff=list(diff)
def load(name):
 global path,old,s
 path=root/name
 old=s=path.read_text()
def replace(a,b):
 global s
 assert s.count(a)==1,(a,s.count(a))
 s=s.replace(a,b)
def save():
 name=str(path.relative_to(root))
 diff.extend(difflib.unified_diff(old.splitlines(True),s.splitlines(True),'a/'+name,'b/'+name))
 path.write_text(s)
load('h2/src/hpack/encoder.rs')
replace('let mut last_index = None;', '''let mut last_index = None;
        static LOCAL: std::sync::LazyLock<bool> = std::sync::LazyLock::new(||
            std::env::var_os("CADDY_SE_EXPERIMENT_HPACK_LOCAL_RAW").is_some_and(|v| v=="1"));
        let mut literal = false;''')
replace('let index = self.table.index(header);','''if matches!(&header, Header::Method(_)) { literal = *LOCAL; }
                    let index = if literal && (64..=4096).contains(&header.value_slice().len()) {
                        Index::NotIndexed(header)
                    } else { self.table.index(header) };''')
replace('self.encode_header(&index, dst);','self.encode_header(&index, dst, literal);')
replace('fn encode_header(&mut self, index: &Index, dst: &mut BytesMut)', 'fn encode_header(&mut self, index: &Index, dst: &mut BytesMut, literal: bool)')
replace('self.encode_header_without_name(', 'self.encode_header_without_name(literal,')
replace('fn encode_header_without_name(\n        &mut self,','fn encode_header_without_name(\n        &mut self, literal: bool,')
for fn in ['encode_not_indexed','encode_not_indexed2']:
 assert s.count(fn+'(')==3
 s=s.replace(fn+'(',fn+'(literal, ').replace('fn '+fn+'(literal, ','fn '+fn+'(literal: bool, ')
s=s.replace('encode_str(header.value_slice(), dst);','encode_value(header.value_slice(), dst, literal);').replace('encode_str(value, dst);','encode_value(value, dst, literal);')
replace('fn encode_str(val:', '''// Only enabled on the dedicated local-origin experiment. Preserve
// sensitive bits, names, response headers and trailers.
fn encode_value(val: &[u8], dst: &mut BytesMut, literal: bool) {
    if literal && (64..=4096).contains(&val.len()) {
        static HIT: std::sync::Once = std::sync::Once::new();
        HIT.call_once(|| eprintln!("local raw nonindexed request"));
        encode_int(val.len(), 7, 0, dst);
        dst.extend_from_slice(val);
    } else {
        encode_str(val, dst);
    }
}

fn encode_str(val:''')
save()
load('src/main.rs')
s+="""
#[cfg(test)]
#[tokio::test(flavor="current_thread")]
async fn literal_request_roundtrip() {
    use http::{Request,Response,HeaderValue};
    tokio::time::timeout(std::time::Duration::from_secs(8),async {
    let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let a=tokio::net::TcpStream::connect(listener.local_addr().unwrap()).await.unwrap();
    let (b,_)=listener.accept().await.unwrap();
    a.set_nodelay(true).unwrap();
    b.set_nodelay(true).unwrap();
    let lengths=[0usize,63,64,126,127,128,255,1024,4096,4097,127];
    let server=tokio::spawn(async move {
        let mut conn=h2::server::handshake(b).await.unwrap();
        for n in lengths {
            let (req,mut tx)=conn.accept().await.unwrap().unwrap();
            let v="x".repeat(n);
            assert_eq!(req.uri().path(),format!("/{}",v));
            let values=req.headers().get_all("x-check").iter().collect::<Vec<_>>();
            assert_eq!(values.len(),2);
            assert_eq!(values[0].as_bytes(),v.as_bytes());
            assert_eq!(values[1].as_bytes(),v.as_bytes());

            tx.send_response(Response::builder().header("x-reply",v).body(()).unwrap(),true).unwrap();
        }
        while let Some(next)=conn.accept().await { next.unwrap(); }
    });
    let (mut client,driver)=h2::client::handshake(a).await.unwrap();
    let task=tokio::spawn(driver);
    for n in lengths {
        let v="x".repeat(n);
        let mut h=HeaderValue::from_bytes(v.as_bytes()).unwrap();
        h.set_sensitive(true);
        let req=Request::builder().uri(format!("http://test.local/{}",v))
            .header("x-check",&*v).header("x-check",h).body(()).unwrap();
        client=client.ready().await.unwrap();
        let (reply,_)=client.send_request(req,true).unwrap();
        assert_eq!(reply.await.unwrap().headers()["x-reply"].as_bytes(),v.as_bytes());
    }
    drop(client);
    task.await.unwrap().unwrap();
    server.await.unwrap();
    }).await.unwrap();
}
"""
save()
out.write_text(''.join(diff))


load('src/front.rs')
# Build the large future only once the destination has been selected.
replace('        let stream = serve_stream(', '        let new_stream = || serve_stream(')
assert s.count('.set(Some(stream))')==3
s=s.replace('.set(Some(stream))','.set(Some(new_stream()))')
replace('            _ => { tokio::spawn(stream); }','            _ => { drop(spawn_pinned_stream(new_stream())); }')
replace('async fn serve_stream(','''// Keep the large stream state outside the Tokio task harness.
#[inline(always)]
fn spawn_pinned_stream<F>(stream: F) -> tokio::task::JoinHandle<()>
where F: std::future::Future<Output = ()> + Send + 'static {
    tokio::spawn(Box::pin(stream))
}

#[cfg(test)]
#[tokio::test]
async fn pinned_stream_completes_and_releases_on_abort() {
    let owner = std::sync::Arc::new([11u8; 9216]);
    let retained = owner.clone();
    let (tx, rx) = tokio::sync::oneshot::channel();
    let task = spawn_pinned_stream(async move {
        tx.send(retained[0]).unwrap();
        std::future::pending::<()>().await;
        drop(retained);
    });
    assert_eq!(rx.await.unwrap(), 11);
    assert_eq!(std::sync::Arc::strong_count(&owner), 2);
    task.abort();
    assert!(task.await.unwrap_err().is_cancelled());
    assert_eq!(std::sync::Arc::strong_count(&owner), 1);
    spawn_pinned_stream(async move { assert_eq!(owner[0], 11); }).await.unwrap();
}

async fn serve_stream(''')
save()
(out.parent/'front-final.rs').write_text(s)

load('h2/src/hpack/decoder.rs')
replace('''                    let entry = self.decode_literal(src, false)?;
                    consume(src);

                    // TODO: Track that this should never be indexed''','''                    let mut entry = self.decode_literal(src, false)?;
                    consume(src);

                    // Propagate the representation to the next HTTP/2 hop.
                    if let Header::Field { ref mut value, .. } = entry {
                        value.set_sensitive(true);
                    }''')
save()
load('h2/src/hpack/table.rs')
replace('''        let statik = index_static(&header);''','''        let statik = index_static(&header);
        if header.is_sensitive() {
            return match statik {
                Some((name, _)) => Index::Name(name, header),
                None => Index::NotIndexed(header),
            };
        }''')
save()
load('src/main.rs')
replace('''            let values=req.headers().get_all("x-check").iter().collect::<Vec<_>>();''','''            let agents=req.headers().get_all("user-agent").iter().collect::<Vec<_>>();
            assert_eq!(agents.len(),2);
            assert!(!agents[0].is_sensitive());
            assert!(agents[1].is_sensitive());
            assert_eq!(agents[0].as_bytes(),v.as_bytes());
            assert_eq!(agents[1].as_bytes(),v.as_bytes());
            let values=req.headers().get_all("x-check").iter().collect::<Vec<_>>();''')
replace('''            .header("x-check",&*v).header("x-check",h).body(()).unwrap();''','''            .header("user-agent",&*v).header("user-agent",h.clone())
            .header("x-check",&*v).header("x-check",h).body(()).unwrap();''')
replace('''            assert_eq!(values[1].as_bytes(),v.as_bytes());''','''            assert_eq!(values[1].as_bytes(),v.as_bytes());
            assert!(values[1].is_sensitive());''')
save()
(out.parent/'main-final.rs').write_text(s)
load('h2/src/hpack/encoder.rs')
replace('''                encode_not_indexed(literal, idx, header.value_slice(), header.is_sensitive(), dst);''','''                // Only local request paths that otherwise use the static name
                // without insertion. Full static hits use Index::Indexed.
                if literal && idx == 4 && matches!(header, Header::Path(_))
                    && (1..64).contains(&header.value_slice().len()) {
                    let path = header.value_slice();
                    dst.extend_from_slice(&[0x04, path.len() as u8]);
                    dst.extend_from_slice(path);
                    static HIT: std::sync::Once = std::sync::Once::new();
                    HIT.call_once(|| eprintln!("local short raw path"));
                    return;
                }
                encode_not_indexed(literal, idx, header.value_slice(), header.is_sensitive(), dst);''')
save()
load('h2/src/proto/streams/prioritize.rs')
replace('''                                    && self.flow.window_size() >= min_next => {
                                let next = &store[current.payload().stream];
                                !next.state.is_scheduled_reset()
                                    && next.send_flow.available().as_size() >= min_next
                                    && next.send_flow.window_size() >= min_next
                                    && matches!(next.pending_send.peek(buffer), Some(Frame::Data(data))
                                        if data.payload().remaining() >= min_next as usize)''','''                                    && self.flow.window_size() > 0 => {
                                let next = &store[current.payload().stream];
                                // Keep the 1 KiB threshold for larger frames. A ready tiny
                                // frame can use its own exact credit when all bytes fit.
                                let need = match next.pending_send.peek(buffer) {
                                    Some(Frame::Data(data)) => match data.payload().remaining() {
                                        n if n >= min_next as usize => Some(min_next),
                                        n @ 1..=128 => {
                                            static SMALL: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
                                                std::env::var_os("CADDY_SE_EXPERIMENT_SMALL_TAIL").is_none_or(|v| v != "0")
                                            });
                                            (*SMALL).then_some(n as u32)
                                        }
                                        _ => None,
                                    },
                                    _ => None,
                                };
                                need.is_some_and(|required| {
                                    let ok = !next.state.is_scheduled_reset()
                                        && self.flow.window_size() >= required
                                        && next.send_flow.available().as_size() >= required
                                        && next.send_flow.window_size() >= required;
                                    if ok && required < min_next {
                                        static HIT: std::sync::Once = std::sync::Once::new();
                                        HIT.call_once(|| eprintln!("eligible short frontend DATA after full DATA"));
                                        if next.send_flow.available().as_size() < min_next {
                                            static LOW: std::sync::Once = std::sync::Once::new();
                                            LOW.call_once(|| eprintln!("short frontend DATA used sub-kib reserved credit"));
                                        }
                                    }
                                    ok
                                })''')
save()
load('src/front.rs')
replace('    #[tokio::test(flavor = "current_thread")]\n    async fn contiguous_front_data_preserves_partial_writes_and_trailers() {\n        struct PartialWriter(TcpStream);\n\n        impl AsyncRead for PartialWriter {\n            fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<\'_>, buf: &mut ReadBuf<\'_>) -> Poll<io::Result<()>> {\n                Pin::new(&mut self.0).poll_read(cx, buf)\n            }\n        }\n\n        impl AsyncWrite for PartialWriter {\n            fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<\'_>, bytes: &[u8]) -> Poll<io::Result<usize>> {\n                Pin::new(&mut self.0).poll_write(cx, &bytes[..bytes.len().min(1024)])\n            }\n\n            fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<\'_>) -> Poll<io::Result<()>> {\n                Pin::new(&mut self.0).poll_flush(cx)\n            }\n\n            fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<\'_>) -> Poll<io::Result<()>> {\n                Pin::new(&mut self.0).poll_shutdown(cx)\n            }\n        }\n\n        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();\n        let address = listener.local_addr().unwrap();\n        let (headers_read, start_data) = tokio::sync::oneshot::channel();\n        let server = tokio::spawn(async move {\n            let (socket, _) = listener.accept().await.unwrap();\n            let mut connection = h2::server::handshake(PartialWriter(socket)).await.unwrap();\n            connection.set_contiguous_front_data(true);\n            let (_, mut reply) = connection.accept().await.unwrap().unwrap();\n            let mut send = reply.send_response(http::Response::new(()), false).unwrap();\n            tokio::select! {\n                signal = start_data => signal.unwrap(),\n                _ = connection.accept() => panic!("connection closed before the response headers arrived"),\n            }\n            send.send_data(bytes::Bytes::from_static(&[0x5a; 16_384]), false).unwrap();\n            send.send_data(bytes::Bytes::from_static(&[0xa5; 16_384]), false).unwrap();\n            let mut trailers = http::HeaderMap::new();\n            trailers.insert("x-complete", "yes".parse().unwrap());\n            send.send_trailers(trailers).unwrap();\n            let _ = connection.accept().await;\n        });\n\n        timeout(Duration::from_secs(3), async {\n            let socket = TcpStream::connect(address).await.unwrap();\n            let (mut client, connection) = h2::client::Builder::new()\n                .initial_window_size(65_535).handshake::<_, bytes::Bytes>(socket).await.unwrap();\n            let driver = tokio::spawn(connection);\n            let request = http::Request::builder().uri("http://localhost/").body(()).unwrap();\n            let (response, _) = client.send_request(request, true).unwrap();\n            let mut body = response.await.unwrap().into_body();\n            headers_read.send(()).unwrap();\n            let mut observed = Vec::new();\n            while let Some(carry) = body.data().await {\n                let carry = carry.unwrap();\n                body.flow_control().release_capacity(carry.len()).unwrap();\n                observed.extend_from_slice(&carry);\n            }\n            assert_eq!(observed.len(), 32_768);\n            assert!(observed[..16_384].iter().all(|byte| *byte == 0x5a));\n            assert!(observed[16_384..].iter().all(|byte| *byte == 0xa5));\n            assert_eq!(body.trailers().await.unwrap().unwrap()["x-complete"], "yes");\n            drop(client);\n            driver.abort();\n            server.await.unwrap();\n        }).await.unwrap();\n    }\n\n','    #[tokio::test(flavor = "current_thread")]\n    async fn contiguous_front_data_preserves_partial_writes_and_trailers() {\n        struct PartialWriter(TcpStream);\n\n        impl AsyncRead for PartialWriter {\n            fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<\'_>, buf: &mut ReadBuf<\'_>) -> Poll<io::Result<()>> {\n                Pin::new(&mut self.0).poll_read(cx, buf)\n            }\n        }\n\n        impl AsyncWrite for PartialWriter {\n            fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<\'_>, bytes: &[u8]) -> Poll<io::Result<usize>> {\n                Pin::new(&mut self.0).poll_write(cx, &bytes[..bytes.len().min(1024)])\n            }\n\n            fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<\'_>) -> Poll<io::Result<()>> {\n                Pin::new(&mut self.0).poll_flush(cx)\n            }\n\n            fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<\'_>) -> Poll<io::Result<()>> {\n                Pin::new(&mut self.0).poll_shutdown(cx)\n            }\n        }\n\n        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();\n        let address = listener.local_addr().unwrap();\n        let (headers_read, start_data) = tokio::sync::oneshot::channel();\n        let server = tokio::spawn(async move {\n            let (socket, _) = listener.accept().await.unwrap();\n            let mut connection = h2::server::handshake(PartialWriter(socket)).await.unwrap();\n            connection.set_contiguous_front_data(true);\n            let (_, mut reply) = connection.accept().await.unwrap().unwrap();\n            let mut send = reply.send_response(http::Response::new(()), false).unwrap();\n            tokio::select! {\n                signal = start_data => signal.unwrap(),\n                _ = connection.accept() => panic!("connection closed before the response headers arrived"),\n            }\n            send.send_data(bytes::Bytes::from_static(&[0x5a; 16_384]), false).unwrap();\n            send.send_data(bytes::Bytes::from_static(&[0xa5; 16_384]), false).unwrap();\n            let mut trailers = http::HeaderMap::new();\n            trailers.insert("x-complete", "yes".parse().unwrap());\n            send.send_trailers(trailers).unwrap();\n            let _ = connection.accept().await;\n        });\n\n        timeout(Duration::from_secs(3), async {\n            let socket = TcpStream::connect(address).await.unwrap();\n            let (mut client, connection) = h2::client::Builder::new()\n                .initial_window_size(65_535).handshake::<_, bytes::Bytes>(socket).await.unwrap();\n            let driver = tokio::spawn(connection);\n            let request = http::Request::builder().uri("http://localhost/").body(()).unwrap();\n            let (response, _) = client.send_request(request, true).unwrap();\n            let mut body = response.await.unwrap().into_body();\n            headers_read.send(()).unwrap();\n            let mut observed = Vec::new();\n            while let Some(carry) = body.data().await {\n                let carry = carry.unwrap();\n                body.flow_control().release_capacity(carry.len()).unwrap();\n                observed.extend_from_slice(&carry);\n            }\n            assert_eq!(observed.len(), 32_768);\n            assert!(observed[..16_384].iter().all(|byte| *byte == 0x5a));\n            assert!(observed[16_384..].iter().all(|byte| *byte == 0xa5));\n            assert_eq!(body.trailers().await.unwrap().unwrap()["x-complete"], "yes");\n            drop(client);\n            driver.abort();\n            server.await.unwrap();\n        }).await.unwrap();\n    }\n\n    #[tokio::test(flavor = "current_thread")]\n    async fn short_following_data_preserves_partial_writes_and_trailers() {\n        struct PartialWriter(TcpStream);\n\n        impl AsyncRead for PartialWriter {\n            fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<\'_>, buf: &mut ReadBuf<\'_>) -> Poll<io::Result<()>> {\n                Pin::new(&mut self.0).poll_read(cx, buf)\n            }\n        }\n\n        impl AsyncWrite for PartialWriter {\n            fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<\'_>, bytes: &[u8]) -> Poll<io::Result<usize>> {\n                Pin::new(&mut self.0).poll_write(cx, &bytes[..bytes.len().min(1024)])\n            }\n\n            fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<\'_>) -> Poll<io::Result<()>> {\n                Pin::new(&mut self.0).poll_flush(cx)\n            }\n\n            fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<\'_>) -> Poll<io::Result<()>> {\n                Pin::new(&mut self.0).poll_shutdown(cx)\n            }\n        }\n\n        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();\n        let address = listener.local_addr().unwrap();\n        let (headers_read, start_data) = tokio::sync::oneshot::channel();\n        let server = tokio::spawn(async move {\n            let (socket, _) = listener.accept().await.unwrap();\n            let mut connection = h2::server::handshake(PartialWriter(socket)).await.unwrap();\n            connection.set_contiguous_front_data(true);\n            let (_, mut reply) = connection.accept().await.unwrap().unwrap();\n            let mut send = reply.send_response(http::Response::new(()), false).unwrap();\n            tokio::select! {\n                signal = start_data => signal.unwrap(),\n                _ = connection.accept() => panic!("connection closed before the response headers arrived"),\n            }\n            send.send_data(bytes::Bytes::from_static(&[0x5a; 16_384]), false).unwrap();\n            send.send_data(bytes::Bytes::from_static(&[0xa5; 2]), false).unwrap();\n            let mut trailers = http::HeaderMap::new();\n            trailers.insert("x-complete", "yes".parse().unwrap());\n            send.send_trailers(trailers).unwrap();\n            let _ = connection.accept().await;\n        });\n\n        timeout(Duration::from_secs(3), async {\n            let socket = TcpStream::connect(address).await.unwrap();\n            let (mut client, connection) = h2::client::Builder::new()\n                .initial_window_size(65_535).handshake::<_, bytes::Bytes>(socket).await.unwrap();\n            let driver = tokio::spawn(connection);\n            let request = http::Request::builder().uri("http://localhost/").body(()).unwrap();\n            let (response, _) = client.send_request(request, true).unwrap();\n            let mut body = response.await.unwrap().into_body();\n            headers_read.send(()).unwrap();\n            let mut observed = Vec::new();\n            while let Some(carry) = body.data().await {\n                let carry = carry.unwrap();\n                body.flow_control().release_capacity(carry.len()).unwrap();\n                observed.extend_from_slice(&carry);\n            }\n            assert_eq!(observed.len(), 16_386);\n            assert!(observed[..16_384].iter().all(|byte| *byte == 0x5a));\n            assert!(observed[16_384..].iter().all(|byte| *byte == 0xa5));\n            assert_eq!(body.trailers().await.unwrap().unwrap()["x-complete"], "yes");\n            drop(client);\n            driver.abort();\n            server.await.unwrap();\n        }).await.unwrap();\n    }\n\n')
save()
(out.parent/'front-final.rs').write_text(s)
out.write_text(''.join(diff))
