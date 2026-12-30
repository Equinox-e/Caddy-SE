"""Bound the total receive credit on a trusted local H2 origin, independently
of stream count. Does not change the public side or enable any early ACK."""
from pathlib import Path
import hashlib
assert __debug__
p=Path("src/direct.rs")
assert hashlib.sha256(p.read_bytes()).hexdigest()=="0156c1c73c201cf30730e16f5497d6485ae0b8db3fede4a16cf3b988afb58dca"
s=p.read_text()
def single(old,new):
 global s
 assert s.count(old)==1,(old,s.count(old))
 s=s.replace(old,new)
single('pub const PACKET_FRAME_LIMIT:', '''// Larger windows can reduce control-only writes, even for streams
// with relatively small bursts. Opt in separately per service. The
// window is one pool per connection, never per incoming subscription.
fn pool_credit(value: Option<&str>, base: u32) -> u32 {
    match value {
        Some("768") => base.max(3 * CONNECTION_WINDOW / 2),
        Some("1024") => base.max(2 * CONNECTION_WINDOW),
        _ => base,
    }
}
static GRPC_POOL: LazyLock<u32> = LazyLock::new(|| {
    pool_credit(std::env::var("CADDY_SE_EXPERIMENT_H2_GRPC_POOL_KIB").ok().as_deref(), CONNECTION_WINDOW)
});
static XHTTP_POOL: LazyLock<Option<String>> = LazyLock::new(|| {
    std::env::var("CADDY_SE_EXPERIMENT_H2_XHTTP_POOL_KIB").ok()
});
pub const PACKET_FRAME_LIMIT:''')
single('''        let (sender, connection) = builder
            .initial_connection_window_size(if self.eager_upload
                && self.promote_origin_window_256 && *INITIAL_XHTTP > CONNECTION_WINDOW
            {
                // A larger per-stream window cannot multiply the connection budget.
                (*INITIAL_XHTTP).min(2 * CONNECTION_WINDOW)
            } else {
                CONNECTION_WINDOW
            })''','''        let credit = if self.eager_upload {
            let base = if self.promote_origin_window_256 && *INITIAL_XHTTP > CONNECTION_WINDOW {
                (*INITIAL_XHTTP).min(2 * CONNECTION_WINDOW)
            } else { CONNECTION_WINDOW };
            pool_credit(XHTTP_POOL.as_deref(),base)
        } else {
            *GRPC_POOL
        };
        let (sender, connection) = builder
            .initial_connection_window_size(credit)''')
p.write_bytes(s.encode())
print('local pool source',hashlib.sha256(p.read_bytes()).hexdigest())
with p.open("ab")as f:f.write(r'''
// Exercise real flow control over a transport much smaller than one frame.
// Partially consume and reset one stream while two independent neighbours
// each transfer more than the entire connection window and finish with
// trailers. An update held back indefinitely would time out the test.
#[cfg(test)]
#[tokio::test(flavor = "current_thread")]
async fn shared_origin_credit_recovers_from_reset() {
    for k in ["512","768","1024"] {
        timeout(Duration::from_secs(8), async {
            let (left, right) = tokio::io::duplex(819);
            let server = tokio::spawn(async move {
                let mut srv = h2::server::handshake(right).await.unwrap();
                while let Some(incoming) = srv.accept().await {
                    let (req, mut respond) = incoming.unwrap();
                    let tag: u8=req.uri().path().trim_start_matches('/').parse().unwrap();
                    let mut stream = respond.send_response(Response::new(()),false).unwrap();
                    tokio::spawn(async move {
                        let mut remaining=1_253_117;
                        while remaining > 0 {
                            stream.reserve_capacity(remaining.min(16_384));
                            let Some(Ok(cnt))=std::future::poll_fn(|cx| stream.poll_capacity(cx)).await else {return};
                            let send=cnt.min(remaining).min(16_384);
                            if send==0 {continue}
                            if stream.send_data(Bytes::from(vec![tag;send]),false).is_err(){return}
                            remaining-=send;
                        }
                        let mut h = http::HeaderMap::new();
                        h.insert("x-complete",http::HeaderValue::from_static("yes"));
                        let _ = stream.send_trailers(h);
                    });
                }
            });
            let window=pool_credit(Some(k),CONNECTION_WINDOW);
            let (mut client,conn)=h2::client::Builder::new()
                .initial_window_size(256*1024)
                .initial_connection_window_size(window)
                .handshake::<_, Bytes>(left).await.unwrap();
            let drive=tokio::spawn(conn);
            let mut tasks=Vec::new();
            for tag in [71_u8,72,73] {
                client=client.ready().await.unwrap();
                let req=Request::get(format!("http://origin/{tag}")).body(()).unwrap();
                let (head,mut stream)=client.send_request(req,true).unwrap();
                tasks.push(tokio::spawn(async move {
                    let mut body=head.await.unwrap().into_body();
                    body.batch_window_updates_balanced();
                    let mut total=0;
                    while let Some(data)=body.data().await {
                        let bytes=data.unwrap();
                        assert!(bytes.iter().all(|b|*b==tag));
                        total+=bytes.len();
                        if tag==71 && total>=16384 {
                            stream.send_reset(h2::Reason::CANCEL);
                            return;
                        }
                        tokio::task::yield_now().await;
                        body.flow_control().release_capacity(bytes.len()).unwrap();
                    }
                    assert_ne!(tag,71);
                    assert_eq!(total,1_253_117);
                    assert_eq!(body.trailers().await.unwrap().unwrap()["x-complete"],"yes");
                }));
            }
            for t in tasks {t.await.unwrap();}
            drive.abort();
            server.abort();
        }).await.unwrap();
    }
}

#[cfg(test)]
#[test]
fn shared_origin_window_is_bounded() {
    for base in [CONNECTION_WINDOW,2*CONNECTION_WINDOW] {
        for s in [None, Some("0"), Some("128"), Some("512"), Some("1048576"), Some("-1")] {
            assert_eq!(pool_credit(s,base),base);
        }
        assert_eq!(pool_credit(Some("768"),base),base.max(768*1024));
        assert_eq!(pool_credit(Some("1024"),base),2*CONNECTION_WINDOW);
    }
}
'''.encode())
print('local pool and tests',hashlib.sha256(p.read_bytes()).hexdigest())
