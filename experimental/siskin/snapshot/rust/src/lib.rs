mod direct;
mod front;
mod tail_clock;
mod packet_origin;

use bytes::Bytes;
use direct::{DirectH2, Downstream, UploadFuture};
use http::uri::{Authority, Scheme};
use http_body::{Body as HttpBody, Frame, SizeHint};
use hyper::body::Incoming;
use hyper::header::{self, HeaderMap, HeaderName, HeaderValue};
use hyper::service::service_fn;
use hyper::{Method, Request, Response, StatusCode, Uri, Version};
use hyper_util::client::legacy::Client;
use hyper_util::rt::{TokioExecutor, TokioIo, TokioTimer};
use hyper_util::server::conn::auto::Builder;
use std::borrow::Cow;
use std::collections::HashMap;
use std::convert::Infallible;
use std::error::Error;
use std::future::Future;
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};
use std::time::Duration;
use tokio::net::{TcpListener, TcpStream};
use tower_service::Service;

type BoxError = Box<dyn Error + Send + Sync>;

enum Body {
    Empty,
    Incoming(Incoming),
    Direct(Downstream),
}

impl HttpBody for Body {
    type Data = Bytes;
    type Error = BoxError;

    fn poll_frame(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Result<Frame<Bytes>, BoxError>>> {
        match self.get_mut() {
            Self::Empty => Poll::Ready(None),
            Self::Incoming(body) => Pin::new(body).poll_frame(cx).map(|f| f.map(|r| r.map_err(Into::into))),
            Self::Direct(body) => Pin::new(body).poll_frame(cx),
        }
    }

    fn is_end_stream(&self) -> bool {
        match self {
            Self::Empty => true,
            Self::Incoming(body) => body.is_end_stream(),
            Self::Direct(body) => body.is_end_stream(),
        }
    }

    fn size_hint(&self) -> SizeHint {
        match self {
            Self::Empty => SizeHint::with_exact(0),
            Self::Incoming(body) => body.size_hint(),
            Self::Direct(body) => body.size_hint(),
        }
    }
}

mod origin_io;
use origin_io::{OriginAddr, OriginIo};

#[derive(Clone)]
struct Endpoint(OriginAddr);

impl Endpoint {
    async fn connect(address: OriginAddr) -> io::Result<OriginIo> {
        OriginIo::dial(address).await
    }
}

impl Service<Uri> for Endpoint {
    type Response = TokioIo<OriginIo>;
    type Error = io::Error;
    type Future = Pin<Box<dyn Future<Output = Result<Self::Response, Self::Error>> + Send>>;

    fn poll_ready(&mut self, _: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        Poll::Ready(Ok(()))
    }

    fn call(&mut self, _: Uri) -> Self::Future {
        let address = self.0.clone();
        Box::pin(async move { Endpoint::connect(address).await.map(TokioIo::new) })
    }
}

struct Upstream {
    client: UpstreamClient,
    authority: Authority,
}

enum UpstreamClient {
    Legacy(Client<Endpoint, Body>),
    Direct(DirectH2),
}

impl UpstreamClient {
    async fn request(
        &self,
        request: Request<Body>,
        coalesce_packet: bool,
        long_xhttp_post: bool,
        deferred_upload: Option<&mut Option<UploadFuture>>,
    ) -> Result<Response<Body>, BoxError> {
        match self {
            Self::Legacy(client) => Ok(client.request(request).await?.map(Body::Incoming)),
            Self::Direct(client) => client.request(request, coalesce_packet, long_xhttp_post, deferred_upload).await,
        }
    }
}

struct Router {
    grpc: Upstream,
    xhttp: Upstream,
    fallback_h2: Upstream,
    fallback_h1: Upstream,
    grpc_prefix: String,
    xhttp_path: String,
    tail_clock: Option<tail_clock::TailClock>,
    coalesce_packets: bool,
    join_xhttp_streams: bool,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test(flavor = "current_thread")]
    async fn one_priority_response_moves_ahead_of_queued_work() {
        use std::sync::atomic::{AtomicBool, Ordering};
        use std::task::Poll;

        let (finished, mut results) = tokio::sync::mpsc::unbounded_channel();
        let mut wake = Vec::new();
        for index in 0..3 {
            let ready = Arc::new(AtomicBool::new(false));
            let activated = Arc::clone(&ready);
            let finished = finished.clone();
            let (registered, waker) = tokio::sync::oneshot::channel();
            let mut registered = Some(registered);
            tokio::spawn(std::future::poll_fn(move |cx| {
                if activated.load(Ordering::Relaxed) {
                    finished.send(index).unwrap();
                    return Poll::Ready(());
                }
                if let Some(registered) = registered.take() {
                    registered.send(cx.waker().clone()).unwrap();
                }
                Poll::Pending
            }));
            wake.push((ready, waker.await.unwrap()));
        }
        tokio::spawn(async move {
            for (index, (ready, waker)) in wake.into_iter().enumerate() {
                ready.store(true, Ordering::Relaxed);
                if index == 0 {
                    waker.wake();
                } else {
                    tokio::task::caddy_wake_response(&waker);
                }
            }
        }).await.unwrap();
        for index in [1, 0, 2] {
            assert_eq!(results.recv().await, Some(index));
        }
    }

    #[test]
    fn normalized_paths_match_fixed_routes() {
        assert_eq!(
            clean_path("//ignored/../TRA%4EsporT.js/session/7").as_deref(),
            Some("/transport.js/session/7")
        );
        assert_eq!(clean_path("/GRPC/").as_deref(), Some("/grpc/"));
        assert_eq!(clean_path("/%ff"), None);
    }

    #[test]
    fn only_the_explicit_loopback_is_accepted() {
        assert!(loopback_socket("127.0.0.1:7662").is_ok());
        assert!(loopback_socket("0.0.0.0:7662").is_err());
        assert!(loopback_socket("127.0.0.1:0").is_err());
    }

    #[tokio::test(flavor = "current_thread")]
    async fn preserves_authority_and_dials_the_configured_origin() {
        check_authority(false).await;
        check_authority(true).await;
    }

    #[tokio::test(flavor = "current_thread")]
    async fn direct_backend_can_reply_while_the_upload_is_open() {
        use front::StreamScheduling::{
            First, PacketUp, Separate, XhttpDuplex, XhttpDuplexFlush, XhttpDuplexPacket, XhttpDuplexPacketDownload, XhttpPackets,
        };
        check_duplex(false, Separate, false, false, false).await;
        check_duplex(true, Separate, false, false, false).await;
        check_duplex(true, First, false, false, false).await;
        check_duplex(true, Separate, true, false, false).await;
        check_duplex(true, PacketUp, true, false, false).await;
        check_duplex(true, XhttpPackets, true, true, false).await;
        check_duplex(true, XhttpPackets, false, true, false).await;
        check_duplex(true, XhttpDuplex, false, true, false).await;
        check_duplex(true, XhttpDuplexFlush, false, true, true).await;
        check_duplex(true, XhttpDuplexFlush, true, true, true).await;
        check_duplex(true, XhttpDuplexPacket, false, true, true).await;
        check_duplex(true, XhttpDuplexPacketDownload, false, true, true).await;
        check_duplex(true, Separate, false, true, false).await;
        check_duplex(true, First, false, true, false).await;
        check_duplex(true, XhttpPackets, false, true, true).await;
        check_duplex(true, XhttpPackets, true, true, true).await;
    }

    #[tokio::test(flavor = "current_thread")]
    async fn balanced_window_promotion_leaves_the_other_stream_unchanged() {
        verify_window_promotion(false).await;
    }

    #[tokio::test(flavor = "current_thread")]
    async fn origin_256k_window_promotion_leaves_the_other_stream_unchanged() {
        verify_window_promotion(true).await;
    }

    async fn verify_window_promotion(expand: bool) {
        const STANDARD: usize = 65_535;
        let larger=if expand { 256 * 1024 } else { 128 * 1024 };
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let addr = listener.local_addr().unwrap();
        let (tx, rx) = tokio::sync::oneshot::channel();
        tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut server = h2::server::handshake(socket).await.unwrap();
            let (_, mut first) = server.accept().await.unwrap().unwrap();
            let first = first.send_response(Response::new(()), false).unwrap();
            let (_, mut second) = server.accept().await.unwrap().unwrap();
            let second = second.send_response(Response::new(()), false).unwrap();
            tx.send([first, second]).unwrap();
            while server.accept().await.is_some() {}
        });
        tokio::time::timeout(Duration::from_secs(3), async {
            let socket = TcpStream::connect(addr).await.unwrap();
            let (client, connection) = h2::client::Builder::new()
                .initial_connection_window_size(direct::CONNECTION_WINDOW)
                .handshake(socket).await.unwrap();
            tokio::spawn(async move { connection.await.unwrap(); });
            let mut client: h2::client::SendRequest<Bytes> = client.ready().await.unwrap();
            let request = || Request::get("http://vpn.invalid/transport.js/").body(()).unwrap();
            let (first, _) = client.send_request(request(), true).unwrap();
            let mut client = client.ready().await.unwrap();
            let (second, _) = client.send_request(request(), true).unwrap();
            let mut first = first.await.unwrap().into_body();
            let mut second = second.await.unwrap().into_body();
            if expand {
                first.promote_stream_window_256();
                first.promote_stream_window_256();
            } else {
                first.promote_stream_window();
                first.promote_stream_window();
            }
            first.batch_window_updates_balanced();
            assert_eq!(first.flow_control().available_capacity(), larger as isize);
            assert_eq!(second.flow_control().available_capacity(), STANDARD as isize);

            let [mut large_sender, mut standard_sender] = rx.await.unwrap();
            large_sender.reserve_capacity(larger);
            while large_sender.capacity() < larger {
                std::future::poll_fn(|cx| large_sender.poll_capacity(cx)).await.unwrap().unwrap();
            }
            standard_sender.reserve_capacity(larger);
            while standard_sender.capacity() < STANDARD {
                std::future::poll_fn(|cx| standard_sender.poll_capacity(cx)).await.unwrap().unwrap();
            }
            assert_eq!(standard_sender.capacity(), STANDARD);

            large_sender.send_data(Bytes::from(vec![0x5a; larger]), true).unwrap();
            standard_sender.send_data(Bytes::from(vec![0xa5; STANDARD]), true).unwrap();
            for (body, required, value) in [(&mut first, larger, 0x5a), (&mut second, STANDARD, 0xa5)] {
                let mut count = 0;
                while let Some(chunk) = body.data().await {
                    let chunk = chunk.unwrap();
                    assert!(chunk.iter().all(|&byte| byte == value));
                    count += chunk.len();
                    body.flow_control().release_capacity(chunk.len()).unwrap();
                }
                assert_eq!(count, required);
            }
        }).await.unwrap();
    }


    async fn check_duplex(
        direct_front: bool,
        scheduling: front::StreamScheduling,
        packet_path: bool,
        join_xhttp_streams: bool,
        eager_xhttp_upload: bool,
    ) {
        use hyper::server::conn::http2;
        use std::net::SocketAddr;

        let hold_download = Arc::new(tokio::sync::Notify::new());
        let release_download = hold_download.clone();
        let origin = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let SocketAddr::V4(origin_addr) = origin.local_addr().unwrap() else { unreachable!() };
        tokio::spawn(async move {
            let (socket, _) = origin.accept().await.unwrap();
            let mut origin = h2::server::handshake(socket).await.unwrap();
            while let Some(Ok((request, mut respond))) = origin.accept().await {
                let hold_download = hold_download.clone();
                tokio::spawn(async move {
                    if request.method() == Method::GET {
                        assert!(request.body().is_end_stream());
                        let mut body = respond.send_response(Response::new(()), false).unwrap();
                        let hold = request.uri().query() == Some("hold");
                        let trailing = request.uri().query() == Some("trailers");
                        body.send_data(Bytes::from_static(b"download-start"), !hold && !trailing).unwrap();
                        if trailing {
                            let mut trailers = HeaderMap::new();
                            trailers.insert("x-test-result", HeaderValue::from_static("download complete"));
                            body.send_trailers(trailers).unwrap();
                        }
                        if hold {
                            hold_download.notified().await;
                            body.send_data(Bytes::from_static(b"download-end"), true).unwrap();
                        }
                        return;
                    }
                    let packet = matches!(request.uri().path(), "/transport.js/session/2" | "/transport.js/session/3");
                    let mut request_body = request.into_body();
                    if packet {
                        assert_eq!(request_body.data().await.unwrap().unwrap(), "short");
                        assert!(request_body.data().await.is_none());
                        let response = Response::builder().status(StatusCode::NO_CONTENT).body(()).unwrap();
                        respond.send_response(response, true).unwrap();
                        return;
                    }
                    assert_eq!(request_body.data().await.unwrap().unwrap(), "first");
                    let mut response_body = respond.send_response(Response::new(()), false).unwrap();
                    response_body.send_data(Bytes::from_static(b"ready"), false).unwrap();
                    assert_eq!(request_body.data().await.unwrap().unwrap(), "second");
                    assert!(request_body.data().await.is_none());
                    let mut trailers = HeaderMap::new();
                    trailers.insert("x-test-result", HeaderValue::from_static("complete"));
                    response_body.send_trailers(trailers).unwrap();
                });
            }
        });
        let router = Arc::new(Router {
            grpc: upstream(origin_addr, true, true, false).unwrap(),
            xhttp: upstream(origin_addr, true, true, eager_xhttp_upload).unwrap(),
            fallback_h2: upstream(origin_addr, true, true, false).unwrap(),
            fallback_h1: upstream(origin_addr, false, false, false).unwrap(),
            grpc_prefix: "/grpc/".into(),
            xhttp_path: "/transport.js".into(),
            tail_clock: tail_clock::TailClock::from_environment(),
            coalesce_packets: true,
            join_xhttp_streams,
        });
        let gateway = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let gateway_addr = gateway.local_addr().unwrap();
        tokio::spawn(async move {
            let (socket, _) = gateway.accept().await.unwrap();
            let router = Arc::new(ConnectionRouter::new(router, &socket, false).unwrap());
            if direct_front {
                let (socket, is_h2) = front::classify(crate::se_tls::Wire::Raw(socket)).await.unwrap();
                assert!(is_h2);
                let promote = matches!(scheduling, front::StreamScheduling::XhttpDuplexPacket | front::StreamScheduling::XhttpDuplexPacketDownload);
                front::serve(socket, router, scheduling, promote, promote).await.unwrap();
                return;
            }
            let service = service_fn(|request: Request<Incoming>| relay(router.clone(), request.map(Body::Incoming)));
            let _ = http2::Builder::new(TokioExecutor::new())
                .serve_connection(TokioIo::new(socket), service).await;
        });
        tokio::time::timeout(Duration::from_secs(3), async {
            let (client, connection) =
                h2::client::handshake(TcpStream::connect(gateway_addr).await.unwrap()).await.unwrap();
            tokio::spawn(async move { let _ = connection.await; });
            let mut client = client.ready().await.unwrap();
            let mut request = Request::post(if packet_path {
                "http://vpn.invalid/transport.js/session/1"
            } else {
                "http://vpn.invalid/transport.js/session"
            }).version(Version::HTTP_2);
            if packet_path {
                request = request.header(header::CONTENT_LENGTH, "11");
            }
            let request = request.body(()).unwrap();
            let (response, mut request_body) = client.send_request(request, false).unwrap();
            if matches!(scheduling, front::StreamScheduling::XhttpDuplexPacket | front::StreamScheduling::XhttpDuplexPacketDownload) {
                let standard = if matches!(scheduling, front::StreamScheduling::XhttpDuplexPacketDownload)
                    && std::env::var("CADDY_SE_EXPERIMENT_H2_INITIAL_CREDIT").as_deref() == Ok("256k")
                { 128 * 1024 } else { 65_535 };
                request_body.reserve_capacity(128 * 1024);
                while request_body.capacity() < standard {
                    std::future::poll_fn(|cx| request_body.poll_capacity(cx)).await.unwrap().unwrap();
                }
                assert_eq!(request_body.capacity(), standard);
            }
            request_body.send_data(Bytes::from_static(b"first"), false).unwrap();
            let mut response_body = response.await.unwrap().into_body();
            assert_eq!(response_body.data().await.unwrap().unwrap(), "ready");
            let mut active_download = None;
            if matches!(scheduling, front::StreamScheduling::XhttpDuplexPacket | front::StreamScheduling::XhttpDuplexPacketDownload) {
                let packet = |sequence| Request::post(format!("http://vpn.invalid/transport.js/session/{sequence}"))
                    .header(header::CONTENT_LENGTH, "5")
                    .body(()).unwrap();
                let mut client = client.ready().await.unwrap();
                let (held, mut held_body) = client.send_request(packet(2), false).unwrap();
                let default = if matches!(scheduling, front::StreamScheduling::XhttpDuplexPacketDownload)
                    && std::env::var("CADDY_SE_EXPERIMENT_H2_INITIAL_CREDIT").as_deref() == Ok("256k")
                { 256 * 1024 } else { 65_535 };
                held_body.reserve_capacity(300 * 1024);
                while held_body.capacity() < default {
                    std::future::poll_fn(|cx| held_body.poll_capacity(cx)).await.unwrap().unwrap();
                }
                assert_eq!(held_body.capacity(), default);
                assert!(tokio::time::timeout(Duration::from_millis(15), async {
                    while held_body.capacity() <= default {
                        std::future::poll_fn(|cx| held_body.poll_capacity(cx)).await.unwrap().unwrap();
                    }
                }).await.is_err());
                assert_eq!(held_body.capacity(), default);
                let mut client = client.ready().await.unwrap();
                if matches!(scheduling, front::StreamScheduling::XhttpDuplexPacketDownload) {
                    let get = |uri| Request::get(uri).body(()).unwrap();
                    let (response, _) = client.send_request(get("http://vpn.invalid/transport.js/session?hold"), true).unwrap();
                    let mut body = response.await.unwrap().into_body();
                    assert_eq!(body.data().await.unwrap().unwrap(), "download-start");
                    active_download = Some(body);
                    client = client.ready().await.unwrap();
                    let (response, _) = client.send_request(get("http://vpn.invalid/transport.js/session"), true).unwrap();
                    let mut body = response.await.unwrap().into_body();
                    assert_eq!(body.data().await.unwrap().unwrap(), "download-start");
                    assert!(body.data().await.is_none());
                    client = client.ready().await.unwrap();
                    let (response, _) = client.send_request(get("http://vpn.invalid/transport.js/session?trailers"), true).unwrap();
                    let mut body = response.await.unwrap().into_body();
                    assert_eq!(body.data().await.unwrap().unwrap(), "download-start");
                    assert!(body.data().await.is_none());
                    assert_eq!(body.trailers().await.unwrap().unwrap()["x-test-result"], "download complete");
                    client = client.ready().await.unwrap();
                }
                let (concurrent, mut concurrent_body) = client.send_request(packet(3), false).unwrap();
                concurrent_body.send_data(Bytes::from_static(b"short"), true).unwrap();
                assert_eq!(concurrent.await.unwrap().status(), StatusCode::NO_CONTENT);
                held_body.send_data(Bytes::from_static(b"short"), true).unwrap();
                assert_eq!(held.await.unwrap().status(), StatusCode::NO_CONTENT);
            }
            request_body.send_data(Bytes::from_static(b"second"), true).unwrap();
            assert!(response_body.data().await.is_none());
            let trailers = response_body.trailers().await.unwrap().unwrap();
            assert_eq!(trailers["x-test-result"], "complete");
            if let Some(mut body) = active_download {
                release_download.notify_one();
                assert_eq!(body.data().await.unwrap().unwrap(), "download-end");
                assert!(body.data().await.is_none());
            }
        }).await.unwrap();
    }

    #[tokio::test]
    async fn small_and_continued_headers_share_the_hpack_table() {
        let (client_io, server_io) = tokio::io::duplex(8192);
        let server = tokio::spawn(async move {
            let mut connection = h2::server::handshake(server_io).await.unwrap();
            while let Some(Ok((request, mut respond))) = connection.accept().await {
                let size = if request.uri().path() == "/large" { 31_000 } else { 12 };
                let response = Response::builder()
                    .header("x-static", "reused")
                    .header("x-value", "x".repeat(size))
                    .header("x-static", "trailing")
                    .body(())
                    .unwrap();
                respond.send_response(response, true).unwrap();
            }
        });
        tokio::time::timeout(Duration::from_secs(3), async {
            let (mut client, connection) = h2::client::Builder::new()
                .max_header_list_size(64 * 1024)
                .handshake::<_, Bytes>(client_io)
                .await
                .unwrap();
            let driver = tokio::spawn(connection);
            for (resource, size) in [("small", 12), ("large", 31_000), ("small", 12)] {
                client = client.ready().await.unwrap();
                let request = Request::get(format!("http://vpn.invalid/{resource}"))
                    .version(Version::HTTP_2)
                    .body(())
                    .unwrap();
                let (response, _) = client.send_request(request, true).unwrap();
                let response = response.await.unwrap();
                assert_eq!(response.headers()["x-value"].as_bytes(), vec![b'x'; size]);
                let repeated: Vec<_> = response.headers().get_all("x-static").iter()
                    .map(|value| value.to_str().unwrap()).collect();
                assert_eq!(repeated, ["reused", "trailing"]);
                assert!(response.into_body().is_end_stream());
            }
            drop(client);
            driver.abort();
        }).await.unwrap();
        server.abort();
    }

    async fn check_authority(direct: bool) {
        use hyper::server::conn::http2;
        use http_body_util::Full;
        use std::net::SocketAddr;

        let backend = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let SocketAddr::V4(backend_addr) = backend.local_addr().unwrap() else {
            unreachable!()
        };
        tokio::spawn(async move {
            let (socket, _) = backend.accept().await.unwrap();
            let service = service_fn(|request: Request<Incoming>| async move {
                let expected = request.uri().authority().unwrap() == "vpn.invalid:8443"
                    && request.uri().path_and_query().unwrap() == "/transport.js/session/1?pad=1"
                    && request.headers()["x-forwarded-for"] == "127.0.0.1"
                    && request.headers()["x-forwarded-host"] == "vpn.invalid:8443";
                let status = if expected { StatusCode::OK } else { StatusCode::BAD_REQUEST };
                Ok::<_, Infallible>(empty(status))
            });
            http2::Builder::new(TokioExecutor::new())
                .serve_connection(TokioIo::new(socket), service)
                .await.unwrap();
        });
        let router = Arc::new(Router {
            grpc: upstream(backend_addr, true, direct, false).unwrap(),
            xhttp: upstream(backend_addr, true, direct, false).unwrap(),
            fallback_h2: upstream(backend_addr, true, direct, false).unwrap(),
            fallback_h1: upstream(backend_addr, false, false, false).unwrap(),
            grpc_prefix: "/grpc/".into(),
            xhttp_path: "/transport.js".into(),
            tail_clock: None,
            coalesce_packets: false,
            join_xhttp_streams: false,
        });
        let gateway = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let SocketAddr::V4(gateway_addr) = gateway.local_addr().unwrap() else {
            unreachable!()
        };
        tokio::spawn(async move {
            let (socket, _) = gateway.accept().await.unwrap();
            let router = Arc::new(ConnectionRouter::new(router, &socket, false).unwrap());
            let service = service_fn(|request: Request<Incoming>| relay(router.clone(), request.map(Body::Incoming)));
            http2::Builder::new(TokioExecutor::new())
                .serve_connection(TokioIo::new(socket), service)
                .await.unwrap();
        });
        let client = Client::builder(TokioExecutor::new())
            .http2_only(true)
            .build(Endpoint(gateway_addr.into()));
        let request = Request::get("http://vpn.invalid:8443/transport.js/session/1?pad=1")
            .header("x-forwarded-for", "192.0.2.100")
            .body(Full::new(Bytes::new()))
            .unwrap();
        let reply = tokio::time::timeout(Duration::from_secs(2), client.request(request))
            .await.unwrap().unwrap();
        assert_eq!(reply.status(), StatusCode::OK);
    }
}

fn clean_path(raw: &str) -> Option<Cow<'_, str>> {
    if raw.starts_with('/')
        && !raw.as_bytes().iter().any(|b| *b == b'%' || b.is_ascii_uppercase() || !b.is_ascii())
        && !raw.contains("//")
        && !raw.contains("/./")
        && !raw.contains("/../")
        && !raw.ends_with("/.")
        && !raw.ends_with("/..")
    {
        return Some(Cow::Borrowed(raw));
    }
    let path = percent_encoding::percent_decode_str(raw).decode_utf8().ok()?;
    let mut path_parts = Vec::new();
    for segment in path.split('/') {
        match segment {
            "" | "." => {}
            ".." => {
                path_parts.pop();
            }
            _ => path_parts.push(segment),
        }
    }
    let mut clean = format!("/{}", path_parts.join("/"));
    if clean.len() > 1 && path.ends_with('/') {
        clean.push('/');
    }
    clean.make_ascii_lowercase();
    Some(Cow::Owned(clean))
}

fn strip_hop_headers(headers: &mut HeaderMap) {
    if headers.contains_key(header::CONNECTION) {
        let connection_names = headers
            .get_all(header::CONNECTION)
            .iter()
            .filter_map(|value| value.to_str().ok())
            .flat_map(|value| value.split(','))
            .filter_map(|name| HeaderName::from_bytes(name.trim().as_bytes()).ok())
            .collect::<Vec<_>>();
        for name in connection_names {
            headers.remove(name);
        }
        headers.remove(header::CONNECTION);
    }
    for name in [
        HeaderName::from_static("keep-alive"),
        HeaderName::from_static("proxy-connection"),
        header::PROXY_AUTHENTICATE,
        header::PROXY_AUTHORIZATION,
        header::TE,
        header::TRANSFER_ENCODING,
        header::UPGRADE,
    ] {
        headers.remove(name);
    }
}

fn empty(status: StatusCode) -> Response<Body> {
    let mut response = Response::new(Body::Empty);
    *response.status_mut() = status;
    response
}

fn packet_upload<B>(request: &Request<B>, path_suffix: &str) -> bool {
    if request.method() != Method::POST || request.headers().contains_key(header::EXPECT) {
        return false;
    }
    let Some((session, sequence)) = path_suffix.strip_prefix('/').and_then(|path| path.split_once('/')) else {
        return false;
    };
    if session.is_empty() || sequence.is_empty() || !sequence.bytes().all(|byte| byte.is_ascii_digit()) {
        return false;
    }
    request.headers().get(header::CONTENT_LENGTH)
        .and_then(|value| value.to_str().ok()?.parse::<usize>().ok())
        .is_some_and(|length| (1..=direct::PACKET_FRAME_LIMIT).contains(&length)
            || (length > direct::PACKET_FRAME_LIMIT && length <= 2 * direct::PACKET_FRAME_LIMIT
                && request.headers().get_all(header::CONTENT_LENGTH).iter().count() == 1
                && !request.headers().contains_key(header::TRAILER)
                && *TWO_PACKET_DATA))
}

async fn relay(router: Arc<ConnectionRouter>, request: Request<Body>) -> Result<Response<Body>, Infallible> {
    relay_request(&router, request, None).await
}

async fn relay_request(
    router: &ConnectionRouter,
    mut request: Request<Body>,
    mut deferred_upload: Option<&mut Option<UploadFuture>>,
) -> Result<Response<Body>, Infallible> {
    if request.method() == Method::CONNECT {
        return Ok(empty(StatusCode::METHOD_NOT_ALLOWED));
    }
    let Some(path) = clean_path(request.uri().path()) else {
        return Ok(empty(StatusCode::BAD_REQUEST));
    };
    let authority = request.uri().authority().cloned()
        .or_else(|| request.headers().get(header::HOST).and_then(|v| v.to_str().ok()?.parse().ok()));
    let (target, use_h2, coalesce_packet, long_xhttp_post) = if path.starts_with(&router.grpc_prefix) {
        deferred_upload = None;
        (&router.grpc, true, false, false)
    } else if let Some(suffix) = path.strip_prefix(&router.xhttp_path)
        .filter(|suffix| suffix.is_empty() || suffix.starts_with('/'))
    {
        let direct_body = matches!(request.body(), Body::Direct(_));
        let packet = (deferred_upload.is_some() || router.coalesce_packets)
            && direct_body && packet_upload(&request, suffix);
        if packet || request.method() != Method::POST {
            deferred_upload = None;
        }
        let coalesce = router.coalesce_packets && packet;
        let long_post = deferred_upload.is_some()
            && direct_body
            && !request.body().is_end_stream()
            && !suffix.trim_matches('/').contains('/');
        (&router.xhttp, true, coalesce, long_post)
    } else if request.version() == Version::HTTP_2 {
        deferred_upload = None;
        (&router.fallback_h2, true, false, false)
    } else {
        deferred_upload = None;
        (&router.fallback_h1, false, false, false)
    };
    if request.uri().scheme() != Some(&Scheme::HTTP) || request.uri().authority().is_none() {
        let Some(path_query) = request.uri().path_and_query().cloned() else {
            return Ok(empty(StatusCode::BAD_REQUEST));
        };
        let outgoing_authority = authority.as_ref().unwrap_or(&target.authority);
        let Ok(uri) = Uri::builder()
            .scheme(Scheme::HTTP)
            .authority(outgoing_authority.clone())
            .path_and_query(path_query)
            .build()
        else {
            return Ok(empty(StatusCode::BAD_REQUEST));
        };
        *request.uri_mut() = uri;
    }
    *request.version_mut() = if use_h2 { Version::HTTP_2 } else { Version::HTTP_11 };
    let headers = request.headers_mut();
    let accepts_trailers = headers.get(header::TE).is_some_and(|value| value == "trailers");
    strip_hop_headers(headers);
    if accepts_trailers {
        headers.insert(header::TE, HeaderValue::from_static("trailers"));
    }
    headers.remove(header::FORWARDED);
    headers.remove(HeaderName::from_static("x-forwarded-host"));
    headers.remove(HeaderName::from_static("x-real-ip")); headers.insert(HeaderName::from_static("x-forwarded-for"), router.peer.clone());
    headers.insert(HeaderName::from_static("x-forwarded-proto"), router.scheme.clone());
    if let Some(authority) = authority.and_then(|a| HeaderValue::from_str(a.as_str()).ok()) {
        headers.insert(HeaderName::from_static("x-forwarded-host"), authority.clone());
        if use_h2 {
            headers.remove(header::HOST);
        } else {
            headers.insert(header::HOST, authority);
        }
    }
    let Ok(mut response) = target.client.request(request, coalesce_packet, long_xhttp_post, deferred_upload).await else {
        return Ok(empty(StatusCode::BAD_GATEWAY));
    };
    strip_hop_headers(response.headers_mut());
    Ok(response)
}

fn loopback_socket(value: &str) -> Result<SocketAddrV4, Box<dyn Error>> {
    let addr = value.parse::<SocketAddrV4>()?;
    if *addr.ip() != Ipv4Addr::LOCALHOST || addr.port() == 0 {
        return Err("expected 127.0.0.1 with a nonzero port".into());
    }
    Ok(addr)
}

fn upstream(address: impl Into<OriginAddr>, h2: bool, direct: bool, eager_upload: bool) -> Result<Upstream, Box<dyn Error>> {
    let address = address.into();
    let authority = address.to_string().parse()?;
    let client = if h2 && direct {
        UpstreamClient::Direct(DirectH2::new(address, eager_upload))
    } else {
        UpstreamClient::Legacy(Client::builder(TokioExecutor::new())
            .http2_only(h2)
            .pool_timer(TokioTimer::new())
            .pool_idle_timeout(Duration::from_secs(120))
            .pool_max_idle_per_host(8)
            .build(Endpoint(address)))
    };
    Ok(Upstream {
        client,
        authority,
    })
}

// The Caddy accept loop owns this handle. Every submitted descriptor is
// consumed, including admission errors. No Go pointer survives the call.
use std::os::fd::{OwnedFd, FromRawFd};
use std::ffi::{CStr, c_char};
use tokio::sync::mpsc;

mod se_tls;
mod site;
pub struct Engine(mpsc::Sender<(OwnedFd,Bytes)>);

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_start(values: *const *const c_char) -> *mut Engine {
    std::panic::catch_unwind(|| {
        let mut options = HashMap::new();
        for (i,key) in ["-grpc","-xhttp","-fallback","-grpc-prefix","-xhttp-path","-certificate","-key"].iter().enumerate() {
            let value = unsafe { CStr::from_ptr(*values.add(i)) }.to_str().ok()?;
            options.insert(key.to_string(),value.to_owned());
        }
        for key in ["-direct-h2","-direct-front","-join-xhttp-streams","-eager-xhttp-upload","-coalesce-packets"] {
            options.insert(key.to_owned(),"on".to_owned());
        }
        options.insert("-inline-streams".to_owned(),"xhttp-duplex-packet-download".to_owned());
        let (ready,result)=std::sync::mpsc::sync_channel(1);
        let (tx,rx)=mpsc::channel(256);
        std::thread::Builder::new().name("se-xhttp".into()).spawn(move || {
            let Ok(rt)=tokio::runtime::Builder::new_current_thread().enable_all().build() else { return };
            if let Err(e)=rt.block_on(run_embedded(options,rx,ready)) {
                eprintln!("XHTTP engine: {e}");
            }
        }).ok()?;
        result.recv_timeout(Duration::from_secs(5)).ok()?;
        Some(Box::into_raw(Box::new(Engine(tx))))
    }).ok().flatten().unwrap_or(std::ptr::null_mut())
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_submit(handle:*const Engine, fd:i32, prefix:*const u8, size:usize) -> i32 {
    let owned=unsafe { OwnedFd::from_raw_fd(fd) };
    if size>65536 || (size!=0 && prefix.is_null()){return 3}
    let ahead=if size==0 { Bytes::new() } else {
        Bytes::copy_from_slice(unsafe {std::slice::from_raw_parts(prefix,size)})
    };
    match unsafe { &*handle }.0.try_send((owned,ahead)) {
        Ok(())=>0,
        Err(mpsc::error::TrySendError::Full(_))=>1,
        Err(mpsc::error::TrySendError::Closed(_))=>2,
    }
}

// Stop accepting new connections. Existing streams keep their runtime until
// their parent connection finishes, even during overlapping config reloads.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_drain(handle:*mut Engine) {
    drop(unsafe { Box::from_raw(handle) });
}

// Bound to one accepted socket. Only the pools and route configuration are
// shared between clients. Never take identity from an incoming HTTP header.
struct ConnectionRouter {
    routes: Arc<Router>,
    peer: HeaderValue,
    scheme: HeaderValue,
}
impl std::ops::Deref for ConnectionRouter {
    type Target = Router;
    fn deref(&self) -> &Router { &self.routes }
}
impl ConnectionRouter {
    fn new(routes: Arc<Router>, socket: &TcpStream, secure: bool) -> io::Result<Self> {
        let ip = socket.peer_addr()?.ip().to_canonical();
        let peer = HeaderValue::from_str(&ip.to_string())
            .map_err(|_| io::Error::other("invalid TCP peer address"))?;
        let scheme = HeaderValue::from_static(if secure { "https" } else { "http" });
        Ok(Self { routes, peer, scheme })
    }
}

async fn run_embedded(options:HashMap<String,String>, mut sockets:mpsc::Receiver<(OwnedFd,Bytes)>,
    ready:std::sync::mpsc::SyncSender<()>) -> Result<(),Box<dyn Error>> {
    let get = |key| options.get(key).map(String::as_str).ok_or("missing required option");
    let mut prefix = clean_path(get("-grpc-prefix")?).ok_or("invalid gRPC prefix")?.into_owned();
    if prefix.len() <= 1 {
        return Err("gRPC prefix must name a route".into());
    }
    if !prefix.ends_with('/') {
        prefix.push('/');
    }
    let xhttp_path = clean_path(get("-xhttp-path")?).ok_or("invalid XHTTP path")?.into_owned();
    if xhttp_path == "/" || xhttp_path.ends_with('/') {
        return Err("XHTTP path must name a route".into());
    }
    let direct = match options.get("-direct-h2").map(String::as_str) {
        None | Some("off") => false,
        Some("on") => true,
        Some(_) => return Err("-direct-h2 must be on or off".into()),
    };
    let direct_front = match options.get("-direct-front").map(String::as_str) {
        None | Some("off") => false,
        Some("on") => true,
        Some(_) => return Err("-direct-front must be on or off".into()),
    };
    let mixed_aware = std::env::var_os("CADDY_SE_EXPERIMENT_PACKET_H1")
        .is_some_and(|mode| mode == "3");
    let batch_front_credit = std::env::var_os("CADDY_SE_EXPERIMENT_BATCH_FRONT_CREDIT")
        .is_some_and(|mode| mode == "1");
    let inline_streams = match options.get("-inline-streams").map(String::as_str) {
        None | Some("off") => front::StreamScheduling::Separate,
        Some("on") if direct_front => front::StreamScheduling::First,
        Some("packet-up") if direct_front => front::StreamScheduling::PacketUp,
        Some("xhttp-packets") if direct_front => front::StreamScheduling::XhttpPackets,
        Some("xhttp-duplex") if direct_front => front::StreamScheduling::XhttpDuplex,
        Some("xhttp-duplex-flush") if direct_front => front::StreamScheduling::XhttpDuplexFlush,
        Some("xhttp-duplex-packet") if direct_front => front::StreamScheduling::XhttpDuplexPacket,
        Some("xhttp-duplex-packet-download") if direct_front => front::StreamScheduling::XhttpDuplexPacketDownload,
        Some(_) => return Err("-inline-streams expects off, on, packet-up, xhttp-packets, xhttp-duplex, xhttp-duplex-flush, xhttp-duplex-packet or xhttp-duplex-packet-download; enabled modes require -direct-front on".into()),
    };
    let coalesce_packets = match options.get("-coalesce-packets").map(String::as_str) {
        None | Some("off") => false,
        Some("on") if direct && direct_front => true,
        Some(_) => return Err("-coalesce-packets requires both direct h2c modes".into()),
    };
    let join_xhttp_streams = match options.get("-join-xhttp-streams").map(String::as_str) {
        None | Some("off") => false,
        Some("on") if direct && direct_front => true,
        Some(_) => return Err("-join-xhttp-streams requires both direct h2c modes".into()),
    };
    let eager_xhttp_upload = match options.get("-eager-xhttp-upload").map(String::as_str) {
        None | Some("off") => false,
        Some("on") if join_xhttp_streams => true,
        Some(_) => return Err("-eager-xhttp-upload requires -join-xhttp-streams on".into()),
    };
    let fallback = loopback_socket(get("-fallback")?)?;
    let router = Arc::new(Router {
        grpc: upstream(OriginAddr::parse(get("-grpc")?)?, true, direct, false)?,
        xhttp: upstream(OriginAddr::parse(get("-xhttp")?)?, true, direct, eager_xhttp_upload)?,
        fallback_h2: upstream(fallback, true, direct, false)?,
        fallback_h1: upstream(fallback, false, false, false)?,
        grpc_prefix: prefix,
        xhttp_path,
        tail_clock: tail_clock::TailClock::from_environment(),
        coalesce_packets,
        join_xhttp_streams,
    });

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
        if socket.set_nodelay(true).is_err() {
            continue;
        }
        let Ok(session) = ConnectionRouter::new(router.clone(), &socket, tls.is_some()) else { continue };
        let router = Arc::new(session);
        let tls=tls.clone();
        tasks.spawn(async move {
            let secure=tls.is_some();
            let socket=match tls {
                None=>se_tls::Wire::Raw(socket),
                Some(acceptor)=>{
                    let stream=se_tls::Prefix{socket,ahead,gather:false,can_park:false,pending_socket:false};
                    let Ok(Ok(mut s))=tokio::time::timeout(Duration::from_secs(8),acceptor.accept(stream)).await else{return};
                    if s.get_ref().1.alpn_protocol()!=Some(b"h2".as_slice()){return}
                    s.get_mut().0.gather=std::env::var("CADDY_SE_EXPERIMENT_TLS_WRITEV").is_ok_and(|v|v=="1");
                    s.get_mut().0.pending_socket=false;
                    s.get_mut().0.can_park=std::env::var("CADDY_SE_EXPERIMENT_READY_READ").as_deref()==Ok("1");
                    se_tls::Wire::Secure(Box::new(s))
                }
            };
            if direct_front {
                let Ok((socket, h2)) = front::classify(socket).await else { return; };
                if secure && !h2 {return;} if h2 {
                    let _ = front::serve(socket, router, inline_streams, batch_front_credit, mixed_aware).await;
                } else {
                    serve_hyper(socket, router, direct).await;
                }
                return;
            }
            serve_hyper(socket, router, direct).await;
        });
    }
    while tasks.join_next().await.is_some() {}
    Ok(())
}

async fn serve_hyper<T>(socket: T, router: Arc<ConnectionRouter>, direct: bool)
where
    T: tokio::io::AsyncRead + tokio::io::AsyncWrite + Send + Unpin + 'static,
{
    let mut conn = Builder::new(TokioExecutor::new());
    conn.http1().timer(TokioTimer::new()).header_read_timeout(Duration::from_secs(60));
    conn.http2().timer(TokioTimer::new());
    if direct {
        conn.http2().initial_connection_window_size(direct::CONNECTION_WINDOW);
    }
    let service = service_fn(|request: Request<Incoming>| relay(router.clone(), request.map(Body::Incoming)));
    let _ = conn.serve_connection(TokioIo::new(socket), service).await;
}

static TWO_PACKET_DATA: std::sync::LazyLock<bool> = std::sync::LazyLock::new(||
    std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_TWO_DATA").is_some_and(|v| v == "1"));

#[test]
fn bounded_numbered_post() {
    for length in [0usize, 16384, 16385, 16494, 32768, 32769] {
        let mut req = Request::post("/s/1").header(header::CONTENT_LENGTH, length.to_string()).body(()).unwrap();
        assert_eq!(packet_upload(&req, "/s/1"), length == 16384 || (*TWO_PACKET_DATA && (16385..=32768).contains(&length)));
        assert!(!packet_upload(&req, "/s"));
        assert!(!packet_upload(&req, "/s/nonseq"));
        req.headers_mut().insert(header::EXPECT, "100-continue".parse().unwrap());
        assert!(!packet_upload(&req, "/s/1"));
    }
}

#[cfg(test)]
mod pair_encoding_tests {
    mod table {
        include!(concat!(env!("CARGO_MANIFEST_DIR"),"/h2/src/hpack/huffman/table.rs"));
    }
use self::table::{ENCODE_CODES, ENCODE_CODE_LENGTHS};

use bytes::{BufMut, BytesMut};

pub fn encode(src: &[u8], dst: &mut BytesMut) {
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

fn encode_plain(src: &[u8], dst: &mut BytesMut) {
    let mut bits = 0u64;
    let mut bits_len = 0;

    for &b in src {
        let nbits = ENCODE_CODE_LENGTHS[b as usize] as usize;
        let code = ENCODE_CODES[b as usize] as u64;

        bits = (bits << nbits) | code;
        bits_len += nbits;

        if bits_len >= 32 {
            let remaining = bits_len - 32;
            dst.put_u32((bits >> remaining) as u32);

            bits_len = remaining;
            if remaining == 0 {
                bits = 0;
            } else {
                bits &= (1 << remaining) - 1;
            }
        }
    }

    if bits_len != 0 {
        // Pad the final byte with the EOS prefix (all ones).
        let padding = 8 - (bits_len % 8);
        let padding = if padding == 8 { 0 } else { padding };
        bits = (bits << padding) | ((1 << padding) - 1);
        bits_len += padding;

        while bits_len != 0 {
            bits_len -= 8;
            dst.put_u8((bits >> bits_len) as u8);
        }
    }
}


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
            let agents=req.headers().get_all("user-agent").iter().collect::<Vec<_>>();
            assert_eq!(agents.len(),2);
            assert!(!agents[0].is_sensitive());
            assert!(agents[1].is_sensitive());
            assert_eq!(agents[0].as_bytes(),v.as_bytes());
            assert_eq!(agents[1].as_bytes(),v.as_bytes());
            let values=req.headers().get_all("x-check").iter().collect::<Vec<_>>();
            assert_eq!(values.len(),2);
            assert_eq!(values[0].as_bytes(),v.as_bytes());
            assert_eq!(values[1].as_bytes(),v.as_bytes());
            assert!(values[1].is_sensitive());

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
            .header("user-agent",&*v).header("user-agent",h.clone())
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
