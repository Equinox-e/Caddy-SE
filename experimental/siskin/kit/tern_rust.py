"""Add an opt-in bounded gather on the local, non-eager HTTP/2 pool."""
import hashlib,lark_rust
original=dict(lark_rust.original)
original['src/direct.rs']='4d8f578072b0410aab2635321f9d67c1188e1455939530d2e0171f49456dcfb0'
def edit(src,needle,new):
 assert src.count(needle)==1,needle[:72]
 return src.replace(needle,new)
def direct(src):
 # As before, only an HTTP/2 frame at the default max is copied. A
 # single pool owns a single peer. No credit, timer, request or RPC
 # semantics are changed. TCP origins and eager uploads are unchanged.
 src=edit(src,'impl DirectH2 {\n    pub fn new(address:',r"""fn grpc_prefix(unix: bool, eager: bool, hint: Option<&str>) -> Option<u16> {
    match (unix, eager, hint) {
        (true, false, Some("1")) => Some(0),
        (true, false, Some("2")) => Some(512),
        _ => None,
    }
}

impl DirectH2 {
    pub fn new(address:""")
 a='        let peer_count = if eager_upload { *XHTTP_PEERS } else { 1 };'
 src=edit(src,a,a+r"""
        let local_prefix = grpc_prefix(matches!(&address, OriginAddr::Unix(_)), eager_upload,
            std::env::var("CADDY_SE_EXPERIMENT_GRPC_BLOCK").ok().as_deref());""")
 src=edit(src,'                Ok("1") if eager_upload => Some(0),\n                _ => None,',
 '                Ok("1") if eager_upload => Some(0),\n                _ => local_prefix,')
 a=src.index('async fn checked_origin_join_respects_the_peer_and_half_close()')
 b=src.index('\n}\n',a)+3
 test=src[a:b]
 test=edit(test,'checked_origin_join_respects_the_peer_and_half_close','local_grpc_full_frame_tail_and_trailers')
 test=edit(test,'    for cap in [16384_u32, 32768] {',r'''    for &suffix in &[1usize, 10, 128, 257] {
     for cap in [16384_u32, 32768] {''')
 test=edit(test,'tokio::io::duplex(223)','tokio::io::duplex(37)')
 test=edit(test,'[vec![17u8; 16384], vec![243u8; 16384]].concat()', '[vec![17u8; 16384], vec![243u8; suffix]].concat()')
 test=edit(test,'.contiguous_default_data(Some(512))','.contiguous_default_data(grpc_prefix(true, false, Some("2")))')
 test=edit(test,'''                upload.send_data(Bytes::from(vec![17u8; 16384]), false).unwrap();
                upload.send_data(Bytes::from(vec![243u8; 16384]), !trailers).unwrap();''','''                let msg = [vec![17u8; 16384], vec![243u8; suffix]].concat();
                upload.send_data(Bytes::from(msg), !trailers).unwrap();''')
 test=test[:test.index('                let expect_join')] + '''                assert_eq!(frames, if cap == 32768 { vec![16384 + suffix] } else { vec![16384, suffix] });
''' + test[test.index('                worker.abort();'):]+'}\n'
 return src+r"""
#[cfg(test)]
#[test]
fn local_grpc_excludes_other_routes() {
    for s in [None, Some(""), Some("0"), Some("1"), Some("2"), Some("-1"), Some("yes")] {
        assert_eq!(grpc_prefix(false,false,s),None);
        assert_eq!(grpc_prefix(false,true,s),None);
        assert_eq!(grpc_prefix(true,true,s),None);
        let want=match s {Some("2")=>Some(512), Some("1")=>Some(0), _=>None};
        assert_eq!(grpc_prefix(true,false,s),want);
    }
}

#[cfg(test)]
#[tokio::test(flavor = "current_thread")]
"""+test
def apply(store):
 out=lark_rust.apply(store)
 key='src/direct.rs'
 assert hashlib.sha256(store[key]).hexdigest()==original[key]and out[key]==store[key]
 out[key]=direct(store[key].decode()).encode()
 return out
