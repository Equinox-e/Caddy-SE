mod direct;
mod front;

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

#[derive(Clone, Copy)]
struct Endpoint(SocketAddrV4);

impl Endpoint {
    async fn connect(address: SocketAddrV4) -> io::Result<TcpStream> {
        let socket = tokio::time::timeout(Duration::from_secs(3), TcpStream::connect(address))
            .await
            .map_err(|_| io::Error::new(io::ErrorKind::TimedOut, "upstream connection timed out"))??;
        socket.set_nodelay(true)?;
        Ok(socket)
    }
}

impl Service<Uri> for Endpoint {
    type Response = TokioIo<TcpStream>;
    type Error = io::Error;
    type Future = Pin<Box<dyn Future<Output = Result<Self::Response, Self::Error>> + Send>>;

    fn poll_ready(&mut self, _: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        Poll::Ready(Ok(()))
    }

    fn call(&mut self, _: Uri) -> Self::Future {
        let address = self.0;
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
        deferred_upload: Option<&mut Option<UploadFuture>>,
    ) -> Result<Response<Body>, BoxError> {
        match self {
            Self::Legacy(client) => Ok(client.request(request).await?.map(Body::Incoming)),
            Self::Direct(client) => client.request(request, coalesce_packet, deferred_upload).await,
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
    coalesce_packets: bool,
    join_xhttp_streams: bool,
}

#[cfg(test)]
mod tests {
    use super::*;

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
            First, PacketUp, Separate, XhttpDuplex, XhttpDuplexFlush, XhttpDuplexPacket, XhttpPackets,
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
        check_duplex(true, Separate, false, true, false).await;
        check_duplex(true, First, false, true, false).await;
        check_duplex(true, XhttpPackets, false, true, true).await;
        check_duplex(true, XhttpPackets, true, true, true).await;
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

        let origin = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let SocketAddr::V4(origin_addr) = origin.local_addr().unwrap() else { unreachable!() };
        tokio::spawn(async move {
            let (socket, _) = origin.accept().await.unwrap();
            let mut origin = h2::server::handshake(socket).await.unwrap();
            while let Some(Ok((request, mut respond))) = origin.accept().await {
                tokio::spawn(async move {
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
            coalesce_packets: true,
            join_xhttp_streams,
        });
        let gateway = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let gateway_addr = gateway.local_addr().unwrap();
        tokio::spawn(async move {
            let (socket, _) = gateway.accept().await.unwrap();
            if direct_front {
                let (socket, is_h2) = front::classify(socket).await.unwrap();
                assert!(is_h2);
                let promote = matches!(scheduling, front::StreamScheduling::XhttpDuplexPacket);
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
            if matches!(scheduling, front::StreamScheduling::XhttpDuplexPacket) {
                let standard = 65_535;
                request_body.reserve_capacity(128 * 1024);
                while request_body.capacity() < standard {
                    std::future::poll_fn(|cx| request_body.poll_capacity(cx)).await.unwrap().unwrap();
                }
                assert_eq!(request_body.capacity(), standard);
            }
            request_body.send_data(Bytes::from_static(b"first"), false).unwrap();
            let mut response_body = response.await.unwrap().into_body();
            assert_eq!(response_body.data().await.unwrap().unwrap(), "ready");
            if matches!(scheduling, front::StreamScheduling::XhttpDuplexPacket) {
                let packet = |sequence| Request::post(format!("http://vpn.invalid/transport.js/session/{sequence}"))
                    .header(header::CONTENT_LENGTH, "5")
                    .body(()).unwrap();
                let mut client = client.ready().await.unwrap();
                let (held, mut held_body) = client.send_request(packet(2), false).unwrap();
                let default = 65_535;
                held_body.reserve_capacity(128 * 1024);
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
        }).await.unwrap();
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
            coalesce_packets: false,
            join_xhttp_streams: false,
        });
        let gateway = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let SocketAddr::V4(gateway_addr) = gateway.local_addr().unwrap() else {
            unreachable!()
        };
        tokio::spawn(async move {
            let (socket, _) = gateway.accept().await.unwrap();
            let service = service_fn(|request: Request<Incoming>| relay(router.clone(), request.map(Body::Incoming)));
            http2::Builder::new(TokioExecutor::new())
                .serve_connection(TokioIo::new(socket), service)
                .await.unwrap();
        });
        let client = Client::builder(TokioExecutor::new())
            .http2_only(true)
            .build(Endpoint(gateway_addr));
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
        .is_some_and(|length| (1..=direct::PACKET_FRAME_LIMIT).contains(&length))
}

async fn relay(router: Arc<Router>, request: Request<Body>) -> Result<Response<Body>, Infallible> {
    relay_request(&router, request, None).await
}

async fn relay_request(
    router: &Router,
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
    let (target, use_h2, coalesce_packet) = if path.starts_with(&router.grpc_prefix) {
        deferred_upload = None;
        (&router.grpc, true, false)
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
        (&router.xhttp, true, coalesce)
    } else if request.version() == Version::HTTP_2 {
        deferred_upload = None;
        (&router.fallback_h2, true, false)
    } else {
        deferred_upload = None;
        (&router.fallback_h1, false, false)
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
    headers.remove("x-forwarded-host");
    headers.insert("x-forwarded-for", HeaderValue::from_static("127.0.0.1"));
    headers.insert("x-forwarded-proto", HeaderValue::from_static("http"));
    if let Some(authority) = authority.and_then(|a| HeaderValue::from_str(a.as_str()).ok()) {
        headers.insert("x-forwarded-host", authority.clone());
        if use_h2 {
            headers.remove(header::HOST);
        } else {
            headers.insert(header::HOST, authority);
        }
    }
    let Ok(mut response) = target.client.request(request, coalesce_packet, deferred_upload).await else {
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

fn upstream(address: SocketAddrV4, h2: bool, direct: bool, eager_upload: bool) -> Result<Upstream, Box<dyn Error>> {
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
        authority: address.to_string().parse()?,
    })
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Box<dyn Error>> {
    let mut args = std::env::args().skip(1);
    let mut options = HashMap::new();
    while let Some(key) = args.next() {
        let value = args.next().ok_or("option requires a value")?;
        if options.insert(key, value).is_some() {
            return Err("duplicate option".into());
        }
    }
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
        Some(_) => return Err("-inline-streams expects off, on, packet-up, xhttp-packets, xhttp-duplex, xhttp-duplex-flush or xhttp-duplex-packet; enabled modes require -direct-front on".into()),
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
        grpc: upstream(loopback_socket(get("-grpc")?)?, true, direct, false)?,
        xhttp: upstream(loopback_socket(get("-xhttp")?)?, true, direct, eager_xhttp_upload)?,
        fallback_h2: upstream(fallback, true, direct, false)?,
        fallback_h1: upstream(fallback, false, false, false)?,
        grpc_prefix: prefix,
        xhttp_path,
        coalesce_packets,
        join_xhttp_streams,
    });
    let listener = TcpListener::bind(loopback_socket(get("-listen")?)?).await?;
    #[cfg(feature = "profile-run")]
    if let Ok(seconds) = std::env::var("CADDY_SE_PROFILE_SECS") {
        let duration = Duration::from_secs(seconds.parse()?);
        tokio::spawn(async move {
            tokio::time::sleep(duration).await;
            std::process::exit(0);
        });
    }
    loop {
        let (socket, _) = listener.accept().await?;
        if socket.set_nodelay(true).is_err() {
            continue;
        }
        let router = router.clone();
        tokio::spawn(async move {
            if direct_front {
                let Ok((socket, h2)) = front::classify(socket).await else { return; };
                if h2 {
                    let _ = front::serve(socket, router, inline_streams, batch_front_credit, mixed_aware).await;
                } else {
                    serve_hyper(socket, router, direct).await;
                }
                return;
            }
            serve_hyper(socket, router, direct).await;
        });
    }
}

async fn serve_hyper<T>(socket: T, router: Arc<Router>, direct: bool)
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
