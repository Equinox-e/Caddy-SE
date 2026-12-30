
#[cfg(test)]
mod local_origin_checks {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};
    use tokio::{net::UnixListener, time::timeout};
    static COUNTER: AtomicU64 = AtomicU64::new(0);

    fn path() -> String {
        format!("/tmp/caddy-se-origin-{}-{}.sock", std::process::id(), COUNTER.fetch_add(1, Ordering::Relaxed))
    }

    #[test]
    fn only_explicit_local_targets_are_accepted() {
        for invalid in ["", "127.0.0.1:0", "0.0.0.0:100", "192.0.2.1:80", "unix/relative",
                        "unix/", "unix//", "unix//x//y", "unix//../q", "unix//run/./x", "unix//run/",
                        "unix/@abstract", "unix//sock|666", "unix//x\0y", "unix//run/{name}.sock"] {
            assert!(OriginAddr::parse(invalid).is_err(), "{invalid:?}");
        }
        assert!(OriginAddr::parse(&format!("unix//{}", "a".repeat(107))).is_err());
        assert!(OriginAddr::parse(&format!("unix//{}", "a".repeat(106))).is_ok());
        assert_eq!(OriginAddr::parse("unix//run/server.sock").unwrap().to_string(), "localhost");
        assert_eq!(OriginAddr::parse("127.0.0.1:7677").unwrap().to_string(), "127.0.0.1:7677");
        assert!(loopback_socket("unix//run/server.sock").is_err());
    }

    #[tokio::test(flavor="current_thread")]
    async fn stale_or_absent_socket_does_not_redirect() {
        let p=path();
        let addr=OriginAddr::parse(&format!("unix/{p}")).unwrap();
        assert!(Endpoint::connect(addr.clone()).await.is_err());
        let listener=UnixListener::bind(&p).unwrap();
        let one=Endpoint::connect(addr.clone()).await.unwrap();
        assert!(matches!(one,OriginIo::Unix(_)));
        drop(listener);
        drop(one);
        assert!(Endpoint::connect(addr).await.is_err());
        std::fs::remove_file(p).unwrap();
    }

    #[tokio::test(flavor="current_thread")]
    async fn h2_unix_authority_and_response_bytes() {
        timeout(Duration::from_secs(8),async {
            let p=path();
            let listener=UnixListener::bind(&p).unwrap();
            let upstream=OriginAddr::parse(&format!("unix/{p}")).unwrap();
            let origin=tokio::spawn(async move {
                let (s,_)=listener.accept().await.unwrap();
                let mut conn=h2::server::handshake(s).await.unwrap();
                let mut seen=0;
                while let Some(r)=conn.accept().await {
                    let (req,mut tx)=r.unwrap();
                    assert_eq!(req.uri().authority().unwrap().as_str(),"web.example:8443");
                    assert_eq!(req.headers()["x-forwarded-for"],"192.0.2.8");
                    let mut stream=tx.send_response(Response::new(()),false).unwrap();
                    stream.send_data(Bytes::from(vec![seen;16384]),true).unwrap();
                    seen+=1;
                }
                seen
            });
            let io=Endpoint::connect(upstream).await.unwrap();
            let (mut h2,conn)=h2::client::handshake(io).await.unwrap();
            let driver=tokio::spawn(conn);
            for i in 0..16u8 {
                h2=h2.ready().await.unwrap();
                let r=Request::get("http://web.example:8443/grpc/").header("x-forwarded-for","192.0.2.8").body(()).unwrap();
                let mut body=h2.send_request(r,true).unwrap().0.await.unwrap().into_body();
                let mut n=0;
                while let Some(part)=body.data().await {
                    let b=part.unwrap();
                    assert!(b.iter().all(|v|*v==i));
                    n+=b.len();
                    body.flow_control().release_capacity(b.len()).unwrap();
                }
                assert_eq!(n,16384);
            }
            drop(h2);
            driver.await.unwrap().unwrap();
            assert_eq!(origin.await.unwrap(),16);
            std::fs::remove_file(p).unwrap();
        }).await.unwrap();
    }
}

