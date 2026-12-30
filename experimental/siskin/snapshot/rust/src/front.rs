use crate::tail_clock::{ActivePacket, PacketActivity, SequentialGet, TerminalWait};
use super::{Body, BoxError, Router, packet_upload, relay_request};
use crate::direct::{CONNECTION_WINDOW, Downstream, InlineOrigin, PACKET_FRAME_LIMIT, UpstreamShard, forward_body_from};
use http_body::{Body as _, Frame};
use std::future::poll_fn;
use std::io::{self, IoSlice};
use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::task::{Context, Poll};
use tokio::io::{AsyncRead, AsyncReadExt, AsyncWrite, ReadBuf};
use tokio::net::TcpStream;
use tokio::time::{Duration, timeout};

const PREFACE: &[u8; 24] = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n";

pub struct PrefacedSocket {
    socket: crate::se_tls::Wire,
    prefix: [u8; PREFACE.len()],
    offset: usize,
    length: usize,
}

pub async fn classify(socket: crate::se_tls::Wire) -> io::Result<(PrefacedSocket, bool)> {
    let mut socket = PrefacedSocket { socket, prefix: [0; PREFACE.len()], offset: 0, length: 0 };
    let h2 = timeout(Duration::from_secs(60), async {
        loop {
            let count = socket.socket.read(&mut socket.prefix[socket.length..]).await?;
            socket.length += count;
            if count == 0 || socket.prefix[..socket.length] != PREFACE[..socket.length] {
                return Ok::<_, io::Error>(false);
            }
            if socket.length == PREFACE.len() {
                return Ok(true);
            }
        }
    }).await.map_err(|_| io::Error::new(io::ErrorKind::TimedOut, "request preface timed out"))??;
    #[cfg(not(test))]
    static TRACE_KX: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| std::env::var("CADDY_SE_EXPERIMENT_H2_NEGOTIATED").is_ok_and(|v|v=="1"));
    #[cfg(not(test))]
    if h2 && *TRACE_KX {
        if let crate::se_tls::Wire::Secure(tls) = &socket.socket {
            let session = tls.get_ref().1;
            if let (Some(version), Some(group), Some(suite)) = (
                session.protocol_version(),
                session.negotiated_key_exchange_group(),
                session.negotiated_cipher_suite(),
            ) {
                eprintln!("SE_H2_NEGOTIATED {:?} {:?} {:?}",version,group.name(),suite.suite());
            }
        }
    }
    Ok((socket, h2))
}

impl PrefacedSocket {
    fn waiting_for_socket(&self, cx: &mut Context<'_>) -> bool {
        self.offset == self.length && tokio::task::coop::has_budget_remaining()
            && self.socket.poll_read_ready(cx).is_pending()
    }
}

impl AsyncRead for PrefacedSocket {
    fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
        if self.offset < self.length {
            let end = self.length.min(self.offset + buf.remaining());
            buf.put_slice(&self.prefix[self.offset..end]);
            self.offset = end;
            return Poll::Ready(Ok(()));
        }
        Pin::new(&mut self.socket).poll_read(cx, buf)
    }
}

impl AsyncWrite for PrefacedSocket {
    fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &[u8]) -> Poll<io::Result<usize>> {
        Pin::new(&mut self.socket).poll_write(cx, buf)
    }

    fn is_write_vectored(&self) -> bool {
        self.socket.is_write_vectored()
    }

    fn poll_write_vectored(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &[IoSlice<'_>]) -> Poll<io::Result<usize>> {
        Pin::new(&mut self.socket).poll_write_vectored(cx, buf)
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.socket).poll_flush(cx)
    }

    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        Pin::new(&mut self.socket).poll_shutdown(cx)
    }
}

#[derive(Clone, Copy)]
pub(crate) struct UseH2ForPacket;

fn allow_first_get(enabled: bool, side_idle: bool, finished: bool, owed: bool) -> bool {
    enabled && side_idle && !finished && !owed
}

#[cfg(test)]
#[test]
fn parent_gets_a_turn_after_one_early_get() {
    let mut owed = false;
    for wanted in [true,false,true,false] {
        let start = allow_first_get(true,true,false,std::mem::take(&mut owed));
        assert_eq!(start,wanted);
        owed = start;
    }
    assert!(!allow_first_get(false,true,false,false));
    assert!(!allow_first_get(true,false,false,false));
    assert!(!allow_first_get(true,true,true,false));
}

#[derive(Clone, Copy)]
pub(crate) struct YieldBeforeCoalescedPacket;

struct ActiveXhttpUpload(Arc<AtomicUsize>);

impl ActiveXhttpUpload {
    fn start(active: &Arc<AtomicUsize>) -> Self {
        active.fetch_add(1, Ordering::Relaxed);
        Self(active.clone())
    }
}

impl Drop for ActiveXhttpUpload {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Relaxed);
    }
}

fn xhttp_suffix<'a>(router: &Router, path: &'a str) -> Option<&'a str> {
    if path.starts_with(&router.grpc_prefix) {
        return None;
    }
    path.strip_prefix(&router.xhttp_path)
        .filter(|suffix| suffix.is_empty() || suffix.starts_with('/'))
}

static ACTIVE_INLINE_RESPONSES: AtomicUsize = AtomicUsize::new(0);

struct InlineResponseActivity(&'static AtomicUsize);

impl InlineResponseActivity {
    fn start(active: &'static AtomicUsize) -> Self {
        active.fetch_add(1, Ordering::AcqRel);
        Self(active)
    }
}

impl Drop for InlineResponseActivity {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

#[cfg(test)]
#[test]
fn headers_flush_requires_pending_body() {
    assert!(!header_flush_ready(false,true));
    assert!(!header_flush_ready(true,false));
    assert!(header_flush_ready(true,true));
}

fn header_flush_ready(enabled: bool, pending: bool) -> bool {
    enabled && pending
}

// Keep the large stream state outside the Tokio task harness.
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

async fn serve_stream(
    route: Option<crate::direct::RouteMeta>,
    flush_headers: Option<Arc<AtomicBool>>,
    router: Arc<crate::ConnectionRouter>,
    request: http::Request<h2::RecvStream>,
    sender: h2::server::SendResponse<bytes::Bytes>,
    flush_after_data: Option<Arc<AtomicBool>>,
    _active_upload: Option<ActiveXhttpUpload>,
    _active_packet: Option<ActivePacket>,
    sequential_get: Option<SequentialGet>,
    signal: Option<Arc<AtomicBool>>,
    active_responses: Option<&'static AtomicUsize>,
    mixed_response: Option<Arc<AtomicBool>>,
) {
    let terminal_wait = router.tail_clock.as_ref().zip(sequential_get)
        .map(|(clock, observation)| TerminalWait::new(clock, observation));
    let request = request.map(|body| {
        let mut d=Downstream::new(body, None);
        d.route=route;
        Body::Direct(d)
    });
    let mut deferred_upload = None;
    let deferred = router.join_xhttp_streams.then_some(&mut deferred_upload);
    // Only the header phase holds this state. Drop it before awaiting
    // either streaming half so delayed bodies cannot retain it.
    let relay = Box::pin(relay_request(&router, request, deferred));
    let Ok(mut response) = relay.await;
    let response_activity = if let (Some(signal), Body::Direct(downstream)) = (signal, response.body_mut()) {
        downstream.signal_data(signal, active_responses, mixed_response);
        active_responses.map(InlineResponseActivity::start)
    } else {
        None
    };
    let Some(mut upload) = deferred_upload else {
        let _ = Box::pin(write_response(flush_headers.as_deref(), response, sender, flush_after_data.as_deref(), response_activity, terminal_wait)).await;
        return;
    };

    let mut upstream = response.extensions_mut().remove::<InlineOrigin>().and_then(InlineOrigin::claim);
    let mut download = Box::pin(write_response(
        flush_headers.as_deref(), response, sender, flush_after_data.as_deref(), response_activity, terminal_wait,
    ));
    let exchange = async {
        tokio::select! {
            biased;
            result = &mut download => {
                if result.is_ok() {
                    // A clean response half-close leaves the upload open.
                    let _ = upload.await;
                }
            }
            _ = &mut upload => {
                let _ = download.await;
            }
        }
    };
    if upstream.is_some() {
        // Drive control frames and the opposite direction even while one body
        // is waiting for its downstream flow-control window.
        let mut exchange = std::pin::pin!(exchange);
        poll_fn(|cx| {
            let mut deferred = false;
            if upstream.as_mut().is_some_and(|driver| driver.poll_exchange(cx, Some(&mut deferred)).is_ready()) {
                upstream = None;
            }
            let result = exchange.as_mut().poll(cx);
            if deferred && upstream.as_mut().is_some_and(|driver| driver.poll_exchange(cx, Some(&mut deferred)).is_ready()) {
                upstream = None;
                if result.is_pending() { return exchange.as_mut().poll(cx); }
            }
            result
        }).await;
    } else {
        exchange.await;
    }
}

async fn write_response(
    flush_headers: Option<&AtomicBool>,
    response: http::Response<Body>,
    mut sender: h2::server::SendResponse<bytes::Bytes>,
    flush_after_data: Option<&AtomicBool>,
    _response_activity: Option<InlineResponseActivity>,
    terminal_wait: Option<TerminalWait<'_>>,
) -> Result<(), BoxError> {
    let (head, mut body) = response.into_parts();
    let response = http::Response::from_parts(head, ());
    if body.is_end_stream() {
        return sender.send_complete_response(response, None).map_err(Into::into);
    }

    // A pending body must not delay HEADERS or a streaming response.
    let first = poll_fn(|cx| Poll::Ready(Pin::new(&mut body).poll_frame(cx))).await;
    let pending = first.is_pending();
    let first = match first {
        Poll::Ready(Some(Ok(frame))) if body.is_end_stream() => match frame.into_data() {
            Ok(data) if data.len() <= PACKET_FRAME_LIMIT => {
                return sender.send_complete_response(response, Some(data)).map_err(Into::into);
            }
            Ok(data) => Some(Ok(Frame::data(data))),
            Err(frame) => Some(Ok(frame)),
        },
        Poll::Ready(frame) => frame,
        Poll::Pending => None,
    };
    let stream = sender.send_response(response, false)?;
    // Reuse the same bounded write pass as the parent. The body future
    // remains registered, including for errors and trailing HEADERS.
    if header_flush_ready(flush_headers.is_some(), pending) {
        mark_data_queued(flush_headers);
        static REPORTED: AtomicBool = AtomicBool::new(false);
        if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
            eprintln!("armed inline GET header flush");
        }
    }
    forward_body_from(body, stream, first, terminal_wait, || mark_data_queued(flush_after_data)).await
}

fn mark_data_queued(flush_after_data: Option<&AtomicBool>) {
    if let Some(flag) = flush_after_data {
        flag.store(true, Ordering::Relaxed);
    }
}

#[derive(Clone, Copy)]
pub enum StreamScheduling {
    Separate,
    First,
    PacketUp,
    XhttpPackets,
    XhttpDuplex,
    XhttpDuplexFlush,
    XhttpDuplexPacket,
    XhttpDuplexPacketDownload,
}

#[derive(Clone, Copy)]
enum InlineOrder {
    PacketFirst,
    StreamFirst,
    ConnectionFirst,
}

impl StreamScheduling {
    fn inline_order(self, router: &Router, request: &http::Request<h2::RecvStream>) -> Option<InlineOrder> {
        match self {
            Self::Separate => None,
            Self::First => Some(InlineOrder::StreamFirst),
            Self::PacketUp | Self::XhttpPackets | Self::XhttpDuplex | Self::XhttpDuplexFlush | Self::XhttpDuplexPacket | Self::XhttpDuplexPacketDownload => {
                let suffix = xhttp_suffix(router, request.uri().path())?;
                if packet_upload(request, suffix) {
                    return Some(InlineOrder::PacketFirst);
                }
                match self {
                    Self::XhttpPackets | Self::XhttpDuplex | Self::XhttpDuplexFlush | Self::XhttpDuplexPacket | Self::XhttpDuplexPacketDownload
                        if request.method() == http::Method::GET && request.body().is_end_stream() =>
                        Some(InlineOrder::StreamFirst),
                    Self::XhttpDuplex | Self::XhttpDuplexFlush | Self::XhttpDuplexPacket | Self::XhttpDuplexPacketDownload
                        if request.method() == http::Method::POST && !request.body().is_end_stream() =>
                        Some(InlineOrder::ConnectionFirst),
                    _ => None,
                }
            }
        }
    }
}

fn front_builder(precredited: bool) -> h2::server::Builder {
    let mut builder = h2::server::Builder::new();
    builder.initial_connection_window_size(CONNECTION_WINDOW);
    if precredited {
        builder.initial_window_size(256 * 1024);
    }
    builder
}

#[cfg(test)]
#[tokio::test]
async fn initial_stream_credit_is_advertised_only_when_enabled() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    for enabled in [false, true] {
        let (mut client, server) = tokio::io::duplex(4096);
        let task = tokio::spawn(async move {
            let _ = front_builder(enabled).handshake::<_, bytes::Bytes>(server).await;
        });
        client.write_all(PREFACE).await.unwrap();
        client.write_all(&[0,0,0,4,0,0,0,0,0]).await.unwrap();
        let mut header = [0u8; 9];
        client.read_exact(&mut header).await.unwrap();
        assert_eq!(&header[3..], &[4,0,0,0,0,0]);
        let len = u32::from_be_bytes([0,header[0],header[1],header[2]]) as usize;
        assert_eq!(len % 6, 0);
        let mut payload = vec![0u8; len];
        client.read_exact(&mut payload).await.unwrap();
        let settings: Vec<_> = payload.chunks_exact(6)
            .filter(|s| s[0] == 0 && s[1] == 4)
            .map(|s| u32::from_be_bytes(s[2..6].try_into().unwrap())).collect();
        assert!(settings.len() <= 1);
        assert_eq!(settings.first().copied().unwrap_or(65535), if enabled { 256 * 1024 } else { 65535 });
        task.await.unwrap();
    }
}

#[cfg(test)]
#[tokio::test]
async fn frame_size_wire_setting() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    for enabled in [false, true] {
        let (mut client, server) = tokio::io::duplex(4096);
        let task = tokio::spawn(async move {
            let mut builder=front_builder(true); if enabled { builder.max_frame_size(32768); } let _ = builder.handshake::<_, bytes::Bytes>(server).await;
        });
        client.write_all(PREFACE).await.unwrap();
        client.write_all(&[0,0,0,4,0,0,0,0,0]).await.unwrap();
        let mut header = [0u8; 9];
        client.read_exact(&mut header).await.unwrap();
        assert_eq!(&header[3..], &[4,0,0,0,0,0]);
        let len = u32::from_be_bytes([0,header[0],header[1],header[2]]) as usize;
        assert_eq!(len % 6, 0);
        let mut payload = vec![0u8; len];
        client.read_exact(&mut payload).await.unwrap();
        let settings: Vec<_> = payload.chunks_exact(6)
            .filter(|s| s[0] == 0 && s[1] == 5)
            .map(|s| u32::from_be_bytes(s[2..6].try_into().unwrap())).collect();
        assert!(settings.len() <= 1);
        assert_eq!(settings.first().copied().unwrap_or(16384), if enabled { 32768 } else { 16384 });
        task.await.unwrap();
    }
}

pub async fn serve(
    socket: PrefacedSocket,
    router: Arc<crate::ConnectionRouter>,
    scheduling: StreamScheduling,
    batch_front_credit: bool,
    mixed_aware: bool,
) -> Result<(), BoxError> {
    // SETTINGS applies to every stream, before a request path is available.
    // Opt in only on the dedicated experimental XHTTP listener.
    static INITIAL: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
        std::env::var("CADDY_SE_EXPERIMENT_H2_INITIAL_CREDIT").as_deref() == Ok("256k")
    });
    let precredited = *INITIAL && matches!(scheduling, StreamScheduling::XhttpDuplexPacketDownload);
    static WIDE: std::sync::LazyLock<bool>=std::sync::LazyLock::new(||
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_WIDE").is_some_and(|v| v=="1"));
    let mut builder=front_builder(precredited);
    if precredited && *WIDE {
        builder.max_frame_size(32768);
        static HIT: std::sync::Once=std::sync::Once::new();
        HIT.call_once(|| eprintln!("advertised 32K receive frames"));
    }
    let mut connection=builder.handshake(socket).await?;
    if precredited {
        static REPORTED: AtomicBool = AtomicBool::new(false);
        if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
            eprintln!("advertised 256 KiB initial HTTP/2 stream credit");
        }
    }
    static FRONT_PAIR: std::sync::LazyLock<Option<bool>> = std::sync::LazyLock::new(|| {
        match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_FRONT_QUEUED_PAIR").as_deref() {
            Ok("1") => Some(false),
            Ok("2") => Some(true),
            _ => None,
        }
    });
    if let Some(guarded) = *FRONT_PAIR {
        connection.set_contiguous_front_data(guarded);
    }
    static INLINE_META: std::sync::LazyLock<bool> = std::sync::LazyLock::new(||
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_INLINE_META").is_some_and(|v| v=="1"));
    let upstream_shard = UpstreamShard::for_frontend();
    let route_template = (*INLINE_META).then(|| crate::direct::RouteMeta::new(upstream_shard));
    let short_posts = router.tail_clock.as_ref().map(|_| PacketActivity::new());
    let mut active_uploads: Option<Arc<AtomicUsize>> = None;
    let mut first = std::pin::pin!(None);
    let mut packet = std::pin::pin!(None);
    let mut download: Option<Pin<Box<Option<_>>>> = None;
    let mut order = InlineOrder::StreamFirst;
    static YIELD_PACKET: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_YIELD_BEFORE_PACKET")
            .is_some_and(|mode| mode == "1")
    });
    let yield_packet = *YIELD_PACKET;
    let write_pass = std::env::var("CADDY_SE_EXPERIMENT_FRONT_WRITE_PASS").is_ok_and(|value| value == "1");
    let tagged_response = write_pass && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_RESPONSE_DATA_WAKE")
        .is_some_and(|mode| mode == "1");
    let response_policy = std::env::var("CADDY_SE_EXPERIMENT_ADAPTIVE_RESPONSE_PRIORITY").ok();
    let adaptive_response = tagged_response && response_policy.as_deref() == Some("1");
    let active_responses = adaptive_response.then_some(&ACTIVE_INLINE_RESPONSES);
    // Mode 2 keeps the lone response fast until another request overlaps.
    let mixed_response_wake = tagged_response && matches!(response_policy.as_deref(), Some("1" | "2"))
        && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_MIXED_RESPONSE_WAKE").is_some_and(|mode| mode == "1");
    let mut mixed_response: Option<Arc<AtomicBool>> = None;
    let mut response_signal: Option<Arc<AtomicBool>> = None;
    let mut write_only_last_poll = false;
    let mut full_poll_armed = false;
    let first_get = mixed_aware && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_GET_FIRST")
        .is_some_and(|v| v == "1");
    let mut owed_upload_poll = false;
    let download_slot = matches!(scheduling, StreamScheduling::XhttpDuplexPacketDownload);
    let dedicated_download = download_slot && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_DEDICATED_GET")
        .is_some_and(|mode| mode == "1");
    let yield_download_to_packet = dedicated_download
        && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_YIELD_DOWNLOAD").is_some_and(|mode| mode == "1");
    let mut download_owns_idle_slot = false;
    let packet_slot = download_slot || matches!(scheduling, StreamScheduling::XhttpDuplexPacket);
    let flush_after_data = (packet_slot || matches!(scheduling, StreamScheduling::XhttpDuplexFlush))
        .then(|| Arc::new(AtomicBool::new(false)));
    loop {
        let mut start_get_now = false;
        let next = if let Some(active) = first.as_mut().as_pin_mut() {
            match order {
                InlineOrder::PacketFirst | InlineOrder::StreamFirst => tokio::select! {
                    biased;
                    () = active => {
                        first.set(None);
                        continue;
                    }
                    next = connection.accept() => next,
                },
                InlineOrder::ConnectionFirst => {
                    let mut active = active;
                    let (completed, packet_completed, download_completed, next) = std::future::poll_fn(|cx| {
                        // Let the connection make newly read DATA visible to the
                        // upload before polling the stream on this wakeup.
                        let response_ready = response_signal.as_ref()
                            .is_some_and(|signal| signal.swap(false, Ordering::AcqRel))
                            && (active_responses.is_none_or(|active| active.load(Ordering::Acquire) >= 2)
                                || mixed_response.as_ref().is_some_and(|mixed| mixed.load(Ordering::Acquire)));
                        let side_idle = packet.is_none()
                            && download.as_ref().is_none_or(|slot| slot.as_ref().get_ref().is_none());
                        let mut completed = false;
                        if response_ready && full_poll_armed && !write_only_last_poll && side_idle
                            && tokio::task::coop::has_budget_remaining()
                        {
                            completed = std::future::Future::poll(Pin::as_mut(&mut active), cx).is_ready();
                            if !completed && flush_after_data.as_ref().is_some_and(|flag| flag.load(Ordering::Relaxed)) {
                                match connection.try_poll_stream_writes_if(cx, PrefacedSocket::waiting_for_socket) {
                                    Ok(true) => {
                                        flush_after_data.as_ref().unwrap().store(false, Ordering::Relaxed);
                                        write_only_last_poll = true;
                                        if active_responses.is_some_and(|active| active.load(Ordering::Acquire) < 2)
                                            && mixed_response.as_ref().is_some_and(|mixed| mixed.load(Ordering::Acquire))
                                        {
                                            static REPORTED: AtomicBool = AtomicBool::new(false);
                                            if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                                                eprintln!("used a write-only pass for one mixed XHTTP response");
                                            }
                                        }
                                        return Poll::Pending;
                                    }
                                    Ok(false) => {}
                                    Err(error) => return Poll::Ready((false, false, false, Some(Some(Err(error))))),
                                }
                            }
                        }
                        // Follow every write-only turn with a full poll. On fallback,
                        // let new client DATA reach the upload before returning.
                        write_only_last_poll = false;
                        let mut incoming = connection.poll_accept(cx);
                        // Only skip one parent turn. Process exactly one newly accepted
                        // bodyless GET before a competing DATA block wakes the backend.
                        let owed = std::mem::take(&mut owed_upload_poll);
                        if allow_first_get(first_get && dedicated_download, side_idle, completed, owed)
                            && tokio::task::coop::has_budget_remaining()
                        {
                            if let Poll::Ready(Some(Ok((request, _)))) = &incoming {
                                if matches!(scheduling.inline_order(&router, request), Some(InlineOrder::StreamFirst)) {
                                    start_get_now = true;
                                    owed_upload_poll = true;
                                    full_poll_armed = false;
                                    if let Poll::Ready(next) = incoming { return Poll::Ready((false, false, false, Some(next))); }
                                }
                            }
                        }
                        completed = completed || std::future::Future::poll(Pin::as_mut(&mut active), cx).is_ready();
                        let download_completed = download.as_mut().and_then(|slot| slot.as_mut().as_pin_mut())
                            .is_some_and(|pending| std::future::Future::poll(pending, cx).is_ready());
                        let packet_completed = packet.as_mut().as_pin_mut()
                            .is_some_and(|pending| std::future::Future::poll(pending, cx).is_ready());
                        let queued = flush_after_data.as_ref()
                            .is_some_and(|flag| flag.swap(false, Ordering::Relaxed));
                        if queued && incoming.is_pending() {
                            // DATA queued by the inline stream can be flushed
                            // before yielding to the same connection again.
                            if write_pass && tokio::task::coop::has_budget_remaining() {
                                match connection.try_poll_stream_writes(cx) {
                                    Ok(true) => {}
                                    Ok(false) => incoming = connection.poll_accept(cx),
                                    Err(error) => incoming = Poll::Ready(Some(Err(error))),
                                }
                            } else {
                                incoming = connection.poll_accept(cx);
                            }
                        }
                        full_poll_armed = incoming.is_pending();
                        match incoming {
                            Poll::Ready(next) => Poll::Ready((completed, packet_completed, download_completed, Some(next))),
                            Poll::Pending if completed || packet_completed || download_completed =>
                                Poll::Ready((completed, packet_completed, download_completed, None)),
                            Poll::Pending => Poll::Pending,
                        }
                    }).await;
                    if completed {
                        first.set(None);
                        response_signal = None;
                        mixed_response = None;
                    }
                    if packet_completed {
                        packet.set(None);
                    }
                    if download_completed {
                        download.as_mut().expect("polled download slot").set(None);
                        download_owns_idle_slot = false;
                    }
                    let Some(next) = next else { continue; };
                    next
                }
            }
        } else if let Some(mut active) = download.as_mut().and_then(|slot| slot.as_mut().as_pin_mut()) {
            // The parent upload can finish while both side streams are active.
            let (download_done, packet_done, next) = std::future::poll_fn(|cx| {
                let download_done = std::future::Future::poll(Pin::as_mut(&mut active), cx).is_ready();
                let packet_done = packet.as_mut().as_pin_mut()
                    .is_some_and(|pending| std::future::Future::poll(pending, cx).is_ready());
                match connection.poll_accept(cx) {
                    Poll::Ready(next) => Poll::Ready((download_done, packet_done, Some(next))),
                    Poll::Pending if download_done || packet_done => Poll::Ready((download_done, packet_done, None)),
                    Poll::Pending => Poll::Pending,
                }
            }).await;
            if download_done {
                download.as_mut().expect("polled download slot").set(None);
                download_owns_idle_slot = false;
            }
            if packet_done {
                packet.set(None);
            }
            let Some(next) = next else { continue; };
            next
        } else if let Some(active) = packet.as_mut().as_pin_mut() {
            // The duplex stream can finish while its packet is still active.
            tokio::select! {
                biased;
                () = active => {
                    packet.set(None);
                    continue;
                }
                next = connection.accept() => next,
            }
        } else {
            connection.accept().await
        };
        let Some(request) = next else { return Ok(()); };
        let (mut request, sender) = request?;
        let mut route = route_template;
        if route.is_none() {
            if let Some(shard) = upstream_shard {
                request.extensions_mut().insert(shard);
            }
        }
        let mut active_upload = None;
        let mut active_packet = None;
        if (mixed_aware || short_posts.is_some() || download_owns_idle_slot || mixed_response.is_some())
            && request.method() == http::Method::POST
        {
            if let Some(suffix) = xhttp_suffix(&router, request.uri().path()) {
                if packet_upload(&request, suffix) {
                    if let Some(mixed) = mixed_response.as_ref() {
                        if !mixed.load(Ordering::Relaxed) {
                            mixed.store(true, Ordering::Release);
                            static REPORTED: AtomicBool = AtomicBool::new(false);
                            if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                                eprintln!("enabled response wake for a mixed XHTTP connection");
                            }
                        }
                    }
                    if download_owns_idle_slot {
                        let mut detached = download.take().expect("occupied download slot");
                        download_owns_idle_slot = false;
                        tokio::spawn(async move {
                            if let Some(active) = detached.as_mut().as_pin_mut() {
                                active.await;
                            }
                        });
                        static REPORTED: AtomicBool = AtomicBool::new(false);
                        if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                            eprintln!("moved an early XHTTP GET to its own task when a packet arrived");
                        }
                    }
                    active_packet = short_posts.as_ref().map(PacketActivity::start);
                    if mixed_aware && active_uploads.as_ref().is_some_and(|active| active.load(Ordering::Relaxed) != 0) {
                        if let Some(m)=route.as_mut() { m.prefer_h2=true; } else { request.extensions_mut().insert(UseH2ForPacket); }
                    }
                } else if mixed_aware && !request.body().is_end_stream() {
                    let active = active_uploads.get_or_insert_with(|| Arc::new(AtomicUsize::new(0)));
                    active_upload = Some(ActiveXhttpUpload::start(active));
                }
            }
        }
        let download_idle = download.as_ref().is_none_or(|slot| slot.as_ref().get_ref().is_none());
        let first_free = first.is_none() && packet.is_none() && download_idle;
        let in_duplex = first.is_some() && matches!(order, InlineOrder::ConnectionFirst);
        let packet_free = in_duplex && packet_slot && packet.is_none();
        let download_free = in_duplex && download_slot && download_idle
            && (dedicated_download || packet.is_some());
        let inline = if first_free || packet_free || download_free {
            scheduling.inline_order(&router, &request)
        } else {
            None
        };
        if yield_packet && packet_free && matches!(inline, Some(InlineOrder::PacketFirst)) {
            if let Some(m)=route.as_mut() { m.yield_first=true; } else { request.extensions_mut().insert(YieldBeforeCoalescedPacket); }
        }
        let inline_upload = first_free && matches!(inline, Some(InlineOrder::ConnectionFirst));
        if inline_upload {
            static FRONT_WINDOW_256: std::sync::LazyLock<u8> = std::sync::LazyLock::new(|| {
                match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_FRONT_WINDOW_256").as_deref() {
                    Ok("1") => 1,
                    Ok("2") => 2,
                    _ => 0,
                }
            });
            match if precredited { 0 } else { *FRONT_WINDOW_256 } {
                1 => {
                    // There is at most one inline upload slot per frontend connection.
                    // Keep the connection window and the remaining streams unchanged.
                    request.body_mut().promote_stream_window_256();
                    static REPORTED: AtomicBool = AtomicBool::new(false);
                    if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                        eprintln!("requested a 256 KiB receive window for an inline XHTTP upload");
                    }
                }
                2 => request.body_mut().promote_stream_window_256_after(48 * 1024),
                _ => {}
            }
            if batch_front_credit {
                request.body_mut().batch_window_updates();
            }
        }
        let inline_download = download_free && matches!(inline, Some(InlineOrder::StreamFirst));
        let flush = if inline_upload {
            flush_after_data.clone()
        } else {
            None
        };
        let signal = (tagged_response && inline_upload).then(|| Arc::new(AtomicBool::new(false)));
        if inline_upload {
            mixed_response = mixed_response_wake.then(|| Arc::new(AtomicBool::new(false)));
            response_signal = signal.clone();
            write_only_last_poll = false;
        }
        let sequential_get = short_posts.as_ref().filter(|_| {
            request.method() == http::Method::GET && request.body().is_end_stream()
                && xhttp_suffix(&router, request.uri().path()).is_some()
        }).and_then(PacketActivity::observe);
        static GET_HEADERS: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_GET_HEADERS").is_some_and(|v| v == "1")
        });
        let flush_headers = if inline_download && mixed_aware && *GET_HEADERS
            && request.method() == http::Method::GET && request.body().is_end_stream()
            && xhttp_suffix(&router, request.uri().path()).is_some()
        {
            flush_after_data.clone()
        } else { None };
        let new_stream = || serve_stream(
            route,
            flush_headers,
            router.clone(), request, sender, flush, active_upload, active_packet,
            sequential_get, signal, active_responses,
            if inline_upload { mixed_response.clone() } else { None },
        );
        match inline {
            Some(preference) if first_free => {
                order = preference;
                first.set(Some(new_stream()));
            }
            Some(InlineOrder::PacketFirst) if packet_free => packet.set(Some(new_stream())),
            _ if inline_download => {
                download_owns_idle_slot = yield_download_to_packet && packet.is_none();
                if dedicated_download && packet.is_none() {
                    static REPORTED: AtomicBool = AtomicBool::new(false);
                    if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                        eprintln!("parked XHTTP GET in its own slot without a pending packet");
                    }
                }
                let slot = download.get_or_insert_with(|| Box::pin(None));
                slot.set(Some(new_stream()));
                if start_get_now {
                    static SEEN: AtomicBool = AtomicBool::new(false);
                    if !SEEN.load(Ordering::Relaxed) && !SEEN.swap(true, Ordering::Relaxed) {
                        eprintln!("polled inline GET before parent upload");
                    }
                    let done = poll_fn(|cx| {
                        let pending = slot.as_mut().as_pin_mut().expect("installed GET");
                        Poll::Ready(std::future::Future::poll(pending, cx).is_ready())
                    }).await;
                    if done {
                        slot.set(None);
                        download_owns_idle_slot = false;
                    }
                }
            }
            _ => { drop(spawn_pinned_stream(new_stream())); }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::AsyncWriteExt;

    #[tokio::test(flavor = "current_thread")]
    async fn flush_after_read_poll_sends_data_and_keeps_accept_live() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut connection = h2::server::handshake(socket).await.unwrap();
            std::future::poll_fn(|cx| {
                assert!(!connection.try_poll_stream_writes(cx).unwrap());
                Poll::Ready(())
            }).await;
            let (_, mut reply) = connection.accept().await.unwrap().unwrap();
            let mut out = reply.send_response(http::Response::new(()), false).unwrap();
            std::future::poll_fn(|cx| {
                assert!(connection.poll_accept(cx).is_pending());
                out.send_data(bytes::Bytes::from_static(b"first"), true).unwrap();
                assert!(connection.try_poll_stream_writes(cx).unwrap());
                Poll::Ready(())
            }).await;

            let (_, mut reply) = connection.accept().await.unwrap().unwrap();
            reply.send_response(http::Response::new(()), true).unwrap();
            let _ = connection.accept().await;
        });
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let socket = TcpStream::connect(addr).await.unwrap();
            let (mut client, connection) = h2::client::handshake(socket).await.unwrap();
            let owner = tokio::spawn(connection);
            let request = || http::Request::builder().uri("http://localhost/").body(()).unwrap();
            let (response, _) = client.send_request(request(), true).unwrap();
            let mut body = response.await.unwrap().into_body();
            assert_eq!(body.data().await.unwrap().unwrap(), b"first"[..]);
            assert!(body.data().await.is_none());
            client = client.ready().await.unwrap();
            let (response, _) = client.send_request(request(), true).unwrap();
            assert!(response.await.unwrap().into_body().is_end_stream());
            drop(client);
            owner.abort();
            server.await.unwrap();
        }).await.unwrap();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn response_readiness_is_set_for_data_before_consumption() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        static TEST_ACTIVE: AtomicUsize = AtomicUsize::new(0);
        let (send_frame, mut frames) = tokio::sync::mpsc::channel::<(bytes::Bytes, bool)>(1);
        let server = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut connection = h2::server::handshake(socket).await.unwrap();
            let (_, mut reply) = connection.accept().await.unwrap().unwrap();
            let mut stream = reply.send_response(http::Response::new(()), false).unwrap();
            let client = async move {
                while let Some((bytes, end)) = frames.recv().await {
                    stream.send_data(bytes, end).unwrap();
                    if end {
                        return;
                    }
                }
            };
            tokio::pin!(client);
            tokio::select! {
                _ = &mut client => {
                    let _ = connection.accept().await;
                }
                _ = connection.accept() => panic!("closed before data was sent"),
            }
        });
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let socket = TcpStream::connect(address).await.unwrap();
            let (mut client, connection) = h2::client::handshake(socket).await.unwrap();
            let owner = tokio::spawn(connection);
            let request = http::Request::builder().uri("http://localhost/").body(()).unwrap();
            let (response, _) = client.send_request(request, true).unwrap();
            let mut body = response.await.unwrap().into_body();
            let signal = Arc::new(AtomicBool::new(false));
            let mixed = Arc::new(AtomicBool::new(false));
            body.signal_data(signal.clone(), Some(&TEST_ACTIVE), Some(mixed.clone()));
            let first = InlineResponseActivity::start(&TEST_ACTIVE);
            let mut other = None;
            for (index, expected) in [false, true, false, true].into_iter().enumerate() {
                if index == 1 {
                    other = Some(InlineResponseActivity::start(&TEST_ACTIVE));
                } else if index == 2 {
                    drop(other.take());
                } else if index == 3 {
                    mixed.store(true, Ordering::Release);
                }
                let bytes = bytes::Bytes::from_static(b"measured data");
                send_frame.send((bytes.clone(), index == 3)).await.unwrap();
                assert_eq!(body.data().await.unwrap().unwrap(), bytes);
                assert_eq!(signal.swap(false, Ordering::AcqRel), expected);
            }
            assert!(body.data().await.is_none());
            drop(first);
            assert_eq!(TEST_ACTIVE.load(Ordering::Acquire), 0);
            drop(client);
            owner.abort();
            server.await.unwrap();
        }).await.unwrap();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn contiguous_front_data_preserves_partial_writes_and_trailers() {
        struct PartialWriter(TcpStream);

        impl AsyncRead for PartialWriter {
            fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_read(cx, buf)
            }
        }

        impl AsyncWrite for PartialWriter {
            fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<'_>, bytes: &[u8]) -> Poll<io::Result<usize>> {
                Pin::new(&mut self.0).poll_write(cx, &bytes[..bytes.len().min(1024)])
            }

            fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_flush(cx)
            }

            fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_shutdown(cx)
            }
        }

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let (headers_read, start_data) = tokio::sync::oneshot::channel();
        let server = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut connection = h2::server::handshake(PartialWriter(socket)).await.unwrap();
            connection.set_contiguous_front_data(true);
            let (_, mut reply) = connection.accept().await.unwrap().unwrap();
            let mut send = reply.send_response(http::Response::new(()), false).unwrap();
            tokio::select! {
                signal = start_data => signal.unwrap(),
                _ = connection.accept() => panic!("connection closed before the response headers arrived"),
            }
            send.send_data(bytes::Bytes::from_static(&[0x5a; 16_384]), false).unwrap();
            send.send_data(bytes::Bytes::from_static(&[0xa5; 16_384]), false).unwrap();
            let mut trailers = http::HeaderMap::new();
            trailers.insert("x-complete", "yes".parse().unwrap());
            send.send_trailers(trailers).unwrap();
            let _ = connection.accept().await;
        });

        timeout(Duration::from_secs(3), async {
            let socket = TcpStream::connect(address).await.unwrap();
            let (mut client, connection) = h2::client::Builder::new()
                .initial_window_size(65_535).handshake::<_, bytes::Bytes>(socket).await.unwrap();
            let driver = tokio::spawn(connection);
            let request = http::Request::builder().uri("http://localhost/").body(()).unwrap();
            let (response, _) = client.send_request(request, true).unwrap();
            let mut body = response.await.unwrap().into_body();
            headers_read.send(()).unwrap();
            let mut observed = Vec::new();
            while let Some(carry) = body.data().await {
                let carry = carry.unwrap();
                body.flow_control().release_capacity(carry.len()).unwrap();
                observed.extend_from_slice(&carry);
            }
            assert_eq!(observed.len(), 32_768);
            assert!(observed[..16_384].iter().all(|byte| *byte == 0x5a));
            assert!(observed[16_384..].iter().all(|byte| *byte == 0xa5));
            assert_eq!(body.trailers().await.unwrap().unwrap()["x-complete"], "yes");
            drop(client);
            driver.abort();
            server.await.unwrap();
        }).await.unwrap();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn ready_after_headers_preserves_partial_writes_and_trailers() {
        struct PartialWriter(TcpStream);

        impl AsyncRead for PartialWriter {
            fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_read(cx, buf)
            }
        }

        impl AsyncWrite for PartialWriter {
            fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<'_>, bytes: &[u8]) -> Poll<io::Result<usize>> {
                Pin::new(&mut self.0).poll_write(cx, &bytes[..bytes.len().min(37)])
            }

            fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_flush(cx)
            }

            fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_shutdown(cx)
            }
        }

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut connection = h2::server::handshake(PartialWriter(socket)).await.unwrap();
            connection.set_contiguous_front_data(true);
            let (_, mut reply) = connection.accept().await.unwrap().unwrap();
            let mut send = reply.send_response(http::Response::new(()), false).unwrap();
            send.send_data(bytes::Bytes::from_static(&[0x5a; 16_384]), false).unwrap();
            send.send_data(bytes::Bytes::from_static(&[0xa5; 513]), false).unwrap();
            let mut trailers = http::HeaderMap::new();
            trailers.insert("x-complete", "yes".parse().unwrap());
            send.send_trailers(trailers).unwrap();
            let _ = connection.accept().await;
        });

        timeout(Duration::from_secs(3), async {
            let socket = TcpStream::connect(address).await.unwrap();
            let (mut client, connection) = h2::client::Builder::new()
                .initial_window_size(65_535).handshake::<_, bytes::Bytes>(socket).await.unwrap();
            let driver = tokio::spawn(connection);
            let request = http::Request::builder().uri("http://localhost/").body(()).unwrap();
            let (response, _) = client.send_request(request, true).unwrap();
            let mut body = response.await.unwrap().into_body();
            let mut observed = Vec::new();
            while let Some(carry) = body.data().await {
                let carry = carry.unwrap();
                body.flow_control().release_capacity(carry.len()).unwrap();
                observed.extend_from_slice(&carry);
            }
            assert_eq!(observed.len(), 16897);
            assert!(observed[..16_384].iter().all(|byte| *byte == 0x5a));
            assert!(observed[16_384..].iter().all(|byte| *byte == 0xa5));
            assert_eq!(body.trailers().await.unwrap().unwrap()["x-complete"], "yes");
            drop(client);
            driver.abort();
            server.await.unwrap();
        }).await.unwrap();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn ready_subframes_preserve_partial_writes_and_trailers() {
        struct PartialWriter(TcpStream);

        impl AsyncRead for PartialWriter {
            fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_read(cx, buf)
            }
        }

        impl AsyncWrite for PartialWriter {
            fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<'_>, bytes: &[u8]) -> Poll<io::Result<usize>> {
                Pin::new(&mut self.0).poll_write(cx, &bytes[..bytes.len().min(37)])
            }

            fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_flush(cx)
            }

            fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_shutdown(cx)
            }
        }

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let (headers_read, start_data) = tokio::sync::oneshot::channel();
        let server = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut connection = h2::server::handshake(PartialWriter(socket)).await.unwrap();
            connection.set_contiguous_front_data(true);
            let (_, mut reply) = connection.accept().await.unwrap().unwrap();
            let mut send = reply.send_response(http::Response::new(()), false).unwrap();
            tokio::select! {
                signal = start_data => signal.unwrap(),
                _ = connection.accept() => panic!("connection closed before the response headers arrived"),
            }
            send.send_data(bytes::Bytes::from_static(&[0x5a; 5_123]), false).unwrap();
            send.send_data(bytes::Bytes::from_static(&[0xa5; 513]), false).unwrap();
            let mut trailers = http::HeaderMap::new();
            trailers.insert("x-complete", "yes".parse().unwrap());
            send.send_trailers(trailers).unwrap();
            let _ = connection.accept().await;
        });

        timeout(Duration::from_secs(3), async {
            let socket = TcpStream::connect(address).await.unwrap();
            let (mut client, connection) = h2::client::Builder::new()
                .initial_window_size(65_535).handshake::<_, bytes::Bytes>(socket).await.unwrap();
            let driver = tokio::spawn(connection);
            let request = http::Request::builder().uri("http://localhost/").body(()).unwrap();
            let (response, _) = client.send_request(request, true).unwrap();
            let mut body = response.await.unwrap().into_body();
            headers_read.send(()).unwrap();
            let mut observed = Vec::new();
            while let Some(carry) = body.data().await {
                let carry = carry.unwrap();
                body.flow_control().release_capacity(carry.len()).unwrap();
                observed.extend_from_slice(&carry);
            }
            assert_eq!(observed.len(), 5636);
            assert!(observed[..5_123].iter().all(|byte| *byte == 0x5a));
            assert!(observed[5_123..].iter().all(|byte| *byte == 0xa5));
            assert_eq!(body.trailers().await.unwrap().unwrap()["x-complete"], "yes");
            drop(client);
            driver.abort();
            server.await.unwrap();
        }).await.unwrap();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn short_following_data_preserves_partial_writes_and_trailers() {
        struct PartialWriter(TcpStream);

        impl AsyncRead for PartialWriter {
            fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_read(cx, buf)
            }
        }

        impl AsyncWrite for PartialWriter {
            fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<'_>, bytes: &[u8]) -> Poll<io::Result<usize>> {
                Pin::new(&mut self.0).poll_write(cx, &bytes[..bytes.len().min(1024)])
            }

            fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_flush(cx)
            }

            fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_shutdown(cx)
            }
        }

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let (headers_read, start_data) = tokio::sync::oneshot::channel();
        let server = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut connection = h2::server::handshake(PartialWriter(socket)).await.unwrap();
            connection.set_contiguous_front_data(true);
            let (_, mut reply) = connection.accept().await.unwrap().unwrap();
            let mut send = reply.send_response(http::Response::new(()), false).unwrap();
            tokio::select! {
                signal = start_data => signal.unwrap(),
                _ = connection.accept() => panic!("connection closed before the response headers arrived"),
            }
            send.send_data(bytes::Bytes::from_static(&[0x5a; 16_384]), false).unwrap();
            send.send_data(bytes::Bytes::from_static(&[0xa5; 2]), false).unwrap();
            let mut trailers = http::HeaderMap::new();
            trailers.insert("x-complete", "yes".parse().unwrap());
            send.send_trailers(trailers).unwrap();
            let _ = connection.accept().await;
        });

        timeout(Duration::from_secs(3), async {
            let socket = TcpStream::connect(address).await.unwrap();
            let (mut client, connection) = h2::client::Builder::new()
                .initial_window_size(65_535).handshake::<_, bytes::Bytes>(socket).await.unwrap();
            let driver = tokio::spawn(connection);
            let request = http::Request::builder().uri("http://localhost/").body(()).unwrap();
            let (response, _) = client.send_request(request, true).unwrap();
            let mut body = response.await.unwrap().into_body();
            headers_read.send(()).unwrap();
            let mut observed = Vec::new();
            while let Some(carry) = body.data().await {
                let carry = carry.unwrap();
                body.flow_control().release_capacity(carry.len()).unwrap();
                observed.extend_from_slice(&carry);
            }
            assert_eq!(observed.len(), 16_386);
            assert!(observed[..16_384].iter().all(|byte| *byte == 0x5a));
            assert!(observed[16_384..].iter().all(|byte| *byte == 0xa5));
            assert_eq!(body.trailers().await.unwrap().unwrap()["x-complete"], "yes");
            drop(client);
            driver.abort();
            server.await.unwrap();
        }).await.unwrap();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn replays_every_byte_after_protocol_detection() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        for (message, expected_h2) in [(PREFACE.as_slice(), true), (b"GET /fallback HTTP/1.1\r\n\r\n".as_slice(), false)] {
            let mut sender = TcpStream::connect(listener.local_addr().unwrap()).await.unwrap();
            let (receiver, _) = listener.accept().await.unwrap();
            let transfer = tokio::spawn(async move {
                sender.write_all(&message[..1]).await.unwrap();
                tokio::task::yield_now().await;
                sender.write_all(&message[1..]).await.unwrap();
            });
            let (mut receiver, h2) = classify(crate::se_tls::Wire::Raw(receiver)).await.unwrap();
            assert_eq!(h2, expected_h2);
            let mut replayed = vec![0; message.len()];
            receiver.read_exact(&mut replayed).await.unwrap();
            assert_eq!(replayed, message);
            transfer.await.unwrap();
        }
    }
}

#[cfg(test)]
mod inline_response_arm_tests {
    use super::*;
    #[tokio::test(flavor = "current_thread")]
    async fn armed_response_wakes_for_next_data_and_stops_at_end() {
        let (client_io, server_io) = tokio::io::duplex(8192);
        let (mut client, connection) = h2::client::handshake(client_io).await.unwrap();
        let sending = tokio::spawn(connection);
        let (registered, ready) = tokio::sync::oneshot::channel();
        let serving = tokio::spawn(async move {
            let mut connection = h2::server::handshake(server_io).await.unwrap();
            let (_request, mut respond) = connection.accept().await.unwrap().unwrap();
            let mut body = respond.send_response(http::Response::new(()), false).unwrap();
            body.send_data(bytes::Bytes::from_static(b"first"), false).unwrap();
            tokio::select! {
                _ = ready => (),
                _ = connection.accept() => panic!("unexpected close"),
            }
            body.send_data(bytes::Bytes::from_static(b"second"), true).unwrap();
            let _ = connection.accept().await;
        });
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let request = http::Request::get("http://origin/transport.js/session").body(()).unwrap();
            let (response, _) = client.send_request(request, true).unwrap();
            let mut body = response.await.unwrap().into_body();
            let mut signal = Some(registered);
            std::future::poll_fn(|cx| {
                let Some(Ok((data, end, armed))) =
                    std::task::ready!(body.poll_data_releasing_and_arming(cx, true))
                else { panic!("expected DATA"); };
                if let Some(notify) = signal.take() {
                    assert_eq!(&data[..], b"first");
                    assert!(!end && armed);
                    notify.send(()).unwrap();
                    Poll::Pending
                } else {
                    assert_eq!(&data[..], b"second");
                    assert!(end && !armed);
                    Poll::Ready(())
                }
            }).await;
        }).await.unwrap();
        serving.abort();
        sending.abort();
    }
}

#[test]
#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
fn compact_stream_and_accept_loop() {
    // The pinned Rust version is part of the footprint contract. Measure
    // the futures by type. The test never constructs an invalid request.
    fn stream<A,B,C,D,E,F,G,H,I,J,K,L,T: std::future::Future>(
        _: impl FnOnce(A,B,C,D,E,F,G,H,I,J,K,L) -> T
    ) -> usize { std::mem::size_of::<T>() }
    fn accept<A,B,C,D,E,T: std::future::Future>(
        _: impl FnOnce(A,B,C,D,E) -> T
    ) -> usize { std::mem::size_of::<T>() }
    let per_stream = stream(serve_stream);
    let per_connection = accept(serve);
    assert!(per_stream <= 768, "stream occupies {per_stream} bytes");
    assert!(per_connection <= 8192, "connection occupies {per_connection} bytes");
}
