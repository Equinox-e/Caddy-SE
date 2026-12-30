#[cfg(test)]
mod footprint_tests {
    use super::*;
    use tokio::net::TcpListener;

    // Drop a future while the mutex is held. A different caller must
    // be able to establish a fresh connection, without changing the
    // generation or publishing half of the cancelled request.
    #[tokio::test(flavor = "current_thread")]
    async fn cancellation_releases_waiter_and_keeps_generation() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let std::net::SocketAddr::V4(address) = listener.local_addr().unwrap() else { unreachable!() };
        let pool = DirectH2::new(address, false);
        let cached = Mutex::new(Cached { generation: u64::MAX, peer: None });
        let lock = cached.lock().await;
        {
            let mut first = Box::pin(pool.connect_if_needed(&cached));
            poll_fn(|cx| {
                assert!(first.as_mut().poll(cx).is_pending());
                Poll::Ready(())
            }).await;
        }
        assert!(lock.peer.is_none());
        assert_eq!(lock.generation, u64::MAX);
        drop(lock);
        let serve = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut connection = h2::server::handshake(socket).await.unwrap();
            while let Some(Ok((_, mut reply))) = connection.accept().await {
                reply.send_response(Response::new(()), true).unwrap();
            }
        });
        timeout(Duration::from_secs(3), async {
            let (a,b,c) = tokio::join!(
                pool.connect_if_needed(&cached),
                pool.connect_if_needed(&cached),
                pool.connect_if_needed(&cached)
            );
            for call in [a,b,c] {
                let (generation, p) = call.unwrap();
                assert_eq!(generation,0);
                let mut out = p.ready().await.unwrap();
                let req = Request::builder().uri("http://fixture/cached").body(()).unwrap();
                let (response, _) = out.sender.send_request(req, true).unwrap();
                assert_eq!(response.await.unwrap().status(), 200);
            }
            let guard = cached.lock().await;
            assert_eq!(guard.generation,0);
            assert!(guard.peer.is_some());
        }).await.unwrap();
        serve.abort();
        let _ = serve.await;
    }

    // An unused local TCP port fails synchronously from the caller's
    // perspective. Neither the mutex nor a stale entry may survive.
    #[tokio::test(flavor = "current_thread")]
    async fn refused_connection_does_not_publish_a_peer() {
        let closed = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let std::net::SocketAddr::V4(address) = closed.local_addr().unwrap() else { unreachable!() };
        drop(closed);
        let pool = DirectH2::new(address, true);
        let cached = Mutex::new(Cached { generation: 18, peer: None });
        for _ in 0..2 {
            let result = timeout(Duration::from_secs(2), pool.connect_if_needed(&cached)).await.unwrap();
            assert!(result.is_err());
            let guard = cached.try_lock().expect("lock not released after error");
            assert!(guard.peer.is_none());
            assert_eq!(guard.generation,18);
        }
    }
}
