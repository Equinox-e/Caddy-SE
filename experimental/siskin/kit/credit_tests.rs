// Guard peer settings, byte ordering and flush-on-backpressure on tiny sockets.
// A complete response to the warmup request ensures we received the peer's
// SETTINGS before sending the pair. All stream activity is on synthetic data.
#[cfg(test)]
#[tokio::test(flavor = "current_thread")]
async fn six_ready_frames_respect_window_and_trailers() {
    for cap in [16384_u32, 32768, 49152] {
        for trailers in [false, true] {
            timeout(Duration::from_secs(5), async {
                let (left, right) = tokio::io::duplex(223);
                let server = tokio::spawn(async move {
                    let mut srv = h2::server::Builder::new()
                        .max_frame_size(cap)
                        .handshake::<_, Bytes>(right).await.unwrap();
                    let (_, mut resp) = srv.accept().await.unwrap().unwrap();
                    resp.send_response(Response::new(()), true).unwrap();
                    let (req, mut respond) = srv.accept().await.unwrap().unwrap();
                    let drive = tokio::spawn(async move { while srv.accept().await.is_some() {} });
                    let mut body = req.into_body();
                    let mut got = Vec::new();
                    let mut frames = Vec::new();
                    while let Some(part) = body.data().await {
                        let data = part.unwrap();
                        assert!(data.len() <= cap as usize);
                        frames.push(data.len());
                        got.extend_from_slice(&data);
                        body.flow_control().release_capacity(data.len()).unwrap();
                    }
                    assert_eq!(got, [vec![17u8; 32768], vec![243u8; 16384]].concat());
                    let tail = body.trailers().await.unwrap();
                    if trailers {
                        assert_eq!(tail.unwrap()["x-flow"], "complete");
                    } else {
                        assert!(tail.is_none());
                    }
                    respond.send_response(Response::new(()), true).unwrap();
                    (frames, drive)
                });
                let (mut client, conn) = h2::client::Builder::new()
                    .contiguous_default_data(Some(512)).pack_ready_origin()
                    .handshake(left).await.unwrap();
                let drive = tokio::spawn(conn);
                let new_req = || Request::post("http://origin/body").body(()).unwrap();
                client = client.ready().await.unwrap();
                assert_eq!(client.send_request(new_req(), true).unwrap().0.await.unwrap().status(), 200);
                client = client.ready().await.unwrap();
                let (resp, mut upload) = client.send_request(new_req(), false).unwrap();
                for _ in 0..4 {upload.send_data(Bytes::from(vec![17u8; 8192]), false).unwrap();}
                upload.send_data(Bytes::from(vec![243u8; 8192]), false).unwrap();
                upload.send_data(Bytes::from(vec![243u8; 8192]), !trailers).unwrap();
                if trailers {
                    let mut h = http::HeaderMap::new();
                    h.insert("x-flow", http::HeaderValue::from_static("complete"));
                    upload.send_trailers(h).unwrap();
                }
                assert_eq!(resp.await.unwrap().status(), 200);
                let (frames, worker) = server.await.unwrap();
                let expect_join = cap >= 32768 &&
                    std::env::var("CADDY_SE_EXPERIMENT_H2_ORIGIN_JOIN_32").is_ok_and(|v| v == "1");
                if std::env::var("CADDY_SE_EXPERIMENT_ORIGIN_RUN").is_ok_and(|v| v=="1") {
                    if expect_join && cap == 49152 &&
                        std::env::var("CADDY_SE_EXPERIMENT_ORIGIN_RUN_KIB").is_ok_and(|v|v=="48") {
                        assert_eq!(frames,vec![49152]);
                    } else {
                        assert_eq!(frames,if expect_join {vec![32768,16384]} else {vec![16384,16384,16384]});
                    }
                }
                worker.abort();
                drive.abort();
            }).await.unwrap();
        }
    }
}
#[cfg(test)]
#[test]
fn response_credit_explicit_only() {
    for s in [None, Some("0"), Some("1"), Some("100"), Some("8192"), Some("-1")] {
        assert_eq!(response_credit(s), None);
    }
    for (s,k) in [("32",32), ("128",128), ("256",256), ("512",512)] {
        assert_eq!(response_credit(Some(s)),Some(k*1024));
        assert!(k*1024<=CONNECTION_WINDOW);
    }
}
