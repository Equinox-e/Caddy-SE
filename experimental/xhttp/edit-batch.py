from pathlib import Path
import sys,difflib
root,out=map(Path,sys.argv[1:])
diff=[]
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
load('h2/src/client.rs')
replace('self.pending.as_ref(), None)','self.pending.as_ref(), None, None)')
replace('self.pending.as_ref(), data)?;', 'self.pending.as_ref(), data, None)?;')
i=s.index('    pub fn send_complete_request(')
method=s[i:s.index('\n    }',i)+6]
extra=method.replace('send_complete_request','send_complete_pair').replace('data: Option<B>,','prefix: B,\n        data: B,').replace('data.is_none(), self.pending.as_ref(), data, None','false, self.pending.as_ref(), Some(data), Some(prefix)')
replace(method,method+'\n\n    /// Queue a bounded pair of DATA frames with their request.\n    #[doc(hidden)]\n'+extra)
save()
load('h2/src/proto/streams/streams.rs')
replace('        final_data: Option<B>,','        final_data: Option<B>,\n        prefix_data: Option<B>,')
replace('if final_data.as_ref().is_some_and(|data| data.remaining() > 16 * 1024) {','''if final_data.as_ref().is_some_and(|data| data.remaining() > 16 * 1024)
            || prefix_data.as_ref().is_some_and(|data| data.remaining() > 16 * 1024 || final_data.is_none()) {''')
a='        if let Some(data) = final_data {'
i=s.index(a)
block=s[i:s.index('\n        }',i)+10]
replace(block,block.replace('final_data','prefix_data').replace('set_end_stream(true)','set_end_stream(false)')+'\n'+block)
save()
load('src/direct.rs')
start=s.index('        let (response, mut stream) = request_sender.send_request(request, false)?;\n        let check_second')
end=s.index('        let driver = if deferred_upload.is_some()',start)
replace(s[start:end],'''        static BATCH: LazyLock<bool> = LazyLock::new(||
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_BATCH_POST").is_some_and(|v| v == "1"));
        let check_second = two_data && first_frame.as_ref().and_then(|f| f.data_ref())
            .is_some_and(|d| d.len() <= PACKET_FRAME_LIMIT) && !inbound.is_end_stream();
        let first_end = inbound.is_end_stream();
        let mut pending_frame = None;
        let mut finish_empty = false;
        if check_second && *BATCH {
            match poll_fn(|cx| Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))).await {
                Poll::Ready(Some(Ok(frame))) if inbound.is_end_stream()
                    && frame.data_ref().is_some_and(|data| data.len() <= PACKET_FRAME_LIMIT) => {
                    let first = first_frame.unwrap().into_data().unwrap();
                    let response = request_sender.send_complete_pair(request, first, frame.into_data().unwrap())?;
                    static BATCHED: std::sync::Once = std::sync::Once::new();
                    BATCHED.call_once(|| eprintln!("batched two XHTTP packet DATA"));
                    return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
                }
                Poll::Ready(Some(item)) => pending_frame = Some(item),
                Poll::Ready(None) => finish_empty = true,
                Poll::Pending => {}
            }
        }
        let (response, mut stream) = request_sender.send_request(request, false)?;
        let done = match first_frame {
            Some(frame) => send_packet_frame(&mut stream, frame, first_end).await?,
            None => false,
        };
        if finish_empty {
            stream.send_data(Bytes::new(), true)?;
        }
        if done || finish_empty {
            return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
        }
''' +s[s.index('        if check_second {',start):end].replace('if check_second {','if check_second && !*BATCH {'))
s+="""
#[tokio::test]
async fn bounded_pair_preserves_bytes_and_credit() {
    tokio::time::timeout(Duration::from_secs(3), async {
        let (left,right) = tokio::io::duplex(2048);
        let server = tokio::spawn(async move {
            let mut srv = h2::server::Builder::new().initial_window_size(1024)
                .handshake::<_,Bytes>(right).await.unwrap();
            let (req,mut respond) = srv.accept().await.unwrap().unwrap();
            let drive = tokio::spawn(async move { while srv.accept().await.is_some() {} });
            let mut body = req.into_body();
            let mut got = Vec::new();
            while let Some(part) = body.data().await {
                let part = part.unwrap();
                got.extend_from_slice(&part);
                body.flow_control().release_capacity(part.len()).unwrap();
            }
            assert_eq!(got, [vec![1u8;16384],vec![2u8;110]].concat());
            respond.send_response(Response::new(()),true).unwrap();
            drive
        });
        let (mut client,conn) = h2::client::handshake(left).await.unwrap();
        let task = tokio::spawn(conn);
        client=client.ready().await.unwrap();
        let req=|| Request::post("http://localhost/a/1").body(()).unwrap();
        assert!(client.send_complete_pair(req(),Bytes::from(vec![1;16385]),Bytes::new()).is_err());
        assert!(client.send_complete_pair(req(),Bytes::new(),Bytes::from(vec![1;16385])).is_err());
        let res=client.send_complete_pair(req(),Bytes::from(vec![1;16384]),Bytes::from(vec![2;110])).unwrap().await.unwrap();
        assert_eq!(res.status(),200);
        server.await.unwrap().abort();
        task.abort();
    }).await.unwrap();
}
"""
save()
(out.parent/'direct-final.rs').write_text(s)
load('h2/src/hpack/huffman/encode.rs')
replace('pub fn encode(src: &[u8], dst: &mut BytesMut) {','''pub fn encode(src: &[u8], dst: &mut BytesMut) {
    static PAIR: std::sync::LazyLock<bool> = std::sync::LazyLock::new(||
        std::env::var_os("CADDY_SE_EXPERIMENT_HPACK_PAIR").is_some_and(|v| v == "1"));
    if src.len() >= 8 && *PAIR {
        static HIT: std::sync::Once = std::sync::Once::new();
        HIT.call_once(|| eprintln!("paired HPACK encoding"));
        encode_pairs(src,dst);
    } else {
        encode_plain(src,dst);
    }
}

fn encode_pairs(src: &[u8], dst: &mut BytesMut) {
    let mut acc=0u64;
    let mut bits=0usize;
    // At most 31 active bits remain before appending up to 32 bits.
    // Older high bits are discarded by the output cast.
    macro_rules! push {
        ($value:expr,$width:expr) => {{
            let width=$width;
            acc=(acc << width) | ($value as u64);
            bits+=width;
            if bits>=32 {
                bits-=32;
                dst.put_u32((acc>>bits) as u32);
            }
        }};
    }
    let mut pairs=src.chunks_exact(2);
    for pair in &mut pairs {
        let a=pair[0] as usize;
        let b=pair[1] as usize;
        let na=ENCODE_CODE_LENGTHS[a] as usize;
        let nb=ENCODE_CODE_LENGTHS[b] as usize;
        if na+nb<=32 {
            push!((ENCODE_CODES[a]<<nb)|ENCODE_CODES[b],na+nb);
        } else {
            push!(ENCODE_CODES[a],na);
            push!(ENCODE_CODES[b],nb);
        }
    }
    if let Some(&v)=pairs.remainder().first() {
        push!(ENCODE_CODES[v as usize],ENCODE_CODE_LENGTHS[v as usize] as usize);
    }
    if bits!=0 {
        let pad=(8-bits%8)%8;
        acc=(acc<<pad)|((1u64<<pad)-1);
        bits+=pad;
        let tail=(acc as u32).to_be_bytes();
        dst.extend_from_slice(&tail[4-bits/8..]);
    }
}

fn encode_plain(src: &[u8], dst: &mut BytesMut) {''')
save()
test_code=s.split('#[cfg(test)]')[0].replace('crate::hpack::huffman::table','self::table')
load('src/main.rs')
s+="""
#[cfg(test)]
mod pair_encoding_tests {
    mod table {
        include!(concat!(env!("CARGO_MANIFEST_DIR"),"/h2/src/hpack/huffman/table.rs"));
    }
""" + test_code + """
    #[test]
    fn verify_pairs() {
        let mut a=BytesMut::new();
        let mut b=BytesMut::new();
        for n in 0..=65535u32 {
            let pair=(n as u16).to_be_bytes();
            let input=[b'a',b'/',b'b',0xff,pair[0],pair[1],b'x',b'0',b'9'];
            a.clear(); b.clear();
            a.extend_from_slice(b"old"); b.extend_from_slice(b"old");
            encode_plain(&input,&mut a); encode_pairs(&input,&mut b);
            assert_eq!(a,b);
        }
        let raw:Vec<u8>=(0..4096).map(|i| ((i*3571+i/11)%256) as u8).collect();
        for n in (0..256).chain([511,1024,4095,4096]) {
            a.clear(); b.clear();
            encode_plain(&raw[..n],&mut a); encode_pairs(&raw[..n],&mut b);
            assert_eq!(a,b);
            b.clear(); encode(&raw[..n], &mut b); assert_eq!(a,b);
        }
    }
}
"""
save()
out.write_text(''.join(diff))
