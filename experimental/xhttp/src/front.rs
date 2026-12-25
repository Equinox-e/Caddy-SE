use super::{Body, BoxError, Router, packet_upload, relay_request};
use crate::direct::{CONNECTION_WINDOW, Downstream, forward_body_from};
use http_body::Body as _;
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
    socket: TcpStream,
    prefix: [u8; PREFACE.len()],
    offset: usize,
    length: usize,
}

pub async fn classify(socket: TcpStream) -> io::Result<(PrefacedSocket, bool)> {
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
    Ok((socket, h2))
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

async fn serve_stream(
    router: Arc<Router>,
    request: http::Request<h2::RecvStream>,
    sender: h2::server::SendResponse<bytes::Bytes>,
    flush_after_data: Option<Arc<AtomicBool>>,
    _active_upload: Option<ActiveXhttpUpload>,
) {
    let request = request.map(|body| Body::Direct(Downstream::new(body, None)));
    let mut deferred_upload = None;
    let deferred = router.join_xhttp_streams.then_some(&mut deferred_upload);
    let Ok(response) = relay_request(&router, request, deferred).await;
    let Some(mut upload) = deferred_upload else {
        let _ = write_response(response, sender, flush_after_data.as_deref()).await;
        return;
    };

    let mut download = std::pin::pin!(write_response(
        response, sender, flush_after_data.as_deref(),
    ));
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
}

async fn write_response(
    response: http::Response<Body>,
    mut sender: h2::server::SendResponse<bytes::Bytes>,
    flush_after_data: Option<&AtomicBool>,
) -> Result<(), BoxError> {
    let (head, body) = response.into_parts();
    let end = body.is_end_stream();
    let stream = sender.send_response(http::Response::from_parts(head, ()), end)?;
    if !end {
        forward_body_from(body, stream, None, || mark_data_queued(flush_after_data)).await?;
    }
    Ok(())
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

pub async fn serve(
    socket: PrefacedSocket,
    router: Arc<Router>,
    scheduling: StreamScheduling,
    batch_front_credit: bool,
    mixed_aware: bool,
) -> Result<(), BoxError> {
    let mut connection = h2::server::Builder::new()
        .initial_connection_window_size(CONNECTION_WINDOW)
        .handshake(socket).await?;
    let mut active_uploads: Option<Arc<AtomicUsize>> = None;
    let mut first = std::pin::pin!(None);
    let mut packet = std::pin::pin!(None);
    let mut download: Option<Pin<Box<Option<_>>>> = None;
    let mut order = InlineOrder::StreamFirst;
    let download_slot = matches!(scheduling, StreamScheduling::XhttpDuplexPacketDownload);
    let packet_slot = download_slot || matches!(scheduling, StreamScheduling::XhttpDuplexPacket);
    let flush_after_data = (packet_slot || matches!(scheduling, StreamScheduling::XhttpDuplexFlush))
        .then(|| Arc::new(AtomicBool::new(false)));
    loop {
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
                        let mut incoming = connection.poll_accept(cx);
                        let completed = std::future::Future::poll(Pin::as_mut(&mut active), cx).is_ready();
                        let download_completed = download.as_mut().and_then(|slot| slot.as_mut().as_pin_mut())
                            .is_some_and(|pending| std::future::Future::poll(pending, cx).is_ready());
                        let packet_completed = packet.as_mut().as_pin_mut()
                            .is_some_and(|pending| std::future::Future::poll(pending, cx).is_ready());
                        let queued = flush_after_data.as_ref()
                            .is_some_and(|flag| flag.swap(false, Ordering::Relaxed));
                        if queued && incoming.is_pending() {
                            // DATA queued by the inline stream can be flushed
                            // before yielding to the same connection again.
                            incoming = connection.poll_accept(cx);
                        }
                        match incoming {
                            Poll::Ready(next) => Poll::Ready((completed, packet_completed, download_completed, Some(next))),
                            Poll::Pending if completed || packet_completed || download_completed =>
                                Poll::Ready((completed, packet_completed, download_completed, None)),
                            Poll::Pending => Poll::Pending,
                        }
                    }).await;
                    if completed {
                        first.set(None);
                    }
                    if packet_completed {
                        packet.set(None);
                    }
                    if download_completed {
                        download.as_mut().expect("polled download slot").set(None);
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
        let mut active_upload = None;
        if mixed_aware && request.method() == http::Method::POST {
            if let Some(suffix) = xhttp_suffix(&router, request.uri().path()) {
                if packet_upload(&request, suffix) {
                    if active_uploads.as_ref().is_some_and(|active| active.load(Ordering::Relaxed) != 0) {
                        request.extensions_mut().insert(UseH2ForPacket);
                    }
                } else if !request.body().is_end_stream() {
                    let active = active_uploads.get_or_insert_with(|| Arc::new(AtomicUsize::new(0)));
                    active_upload = Some(ActiveXhttpUpload::start(active));
                }
            }
        }
        let download_idle = download.as_ref().is_none_or(|slot| slot.as_ref().get_ref().is_none());
        let first_free = first.is_none() && packet.is_none() && download_idle;
        let in_duplex = first.is_some() && matches!(order, InlineOrder::ConnectionFirst);
        let packet_free = in_duplex && packet_slot && packet.is_none();
        let download_free = in_duplex && download_slot && packet.is_some() && download_idle;
        let inline = if first_free || packet_free || download_free {
            scheduling.inline_order(&router, &request)
        } else {
            None
        };
        let inline_upload = first_free && matches!(inline, Some(InlineOrder::ConnectionFirst));
        if batch_front_credit && inline_upload {
            // Batch credit updates for this stream without changing its window.
            request.body_mut().batch_window_updates();
        }
        let inline_download = download_free && matches!(inline, Some(InlineOrder::StreamFirst));
        let flush = if inline_upload {
            flush_after_data.clone()
        } else {
            None
        };
        let stream = serve_stream(router.clone(), request, sender, flush, active_upload);
        match inline {
            Some(preference) if first_free => {
                order = preference;
                first.set(Some(stream));
            }
            Some(InlineOrder::PacketFirst) if packet_free => packet.set(Some(stream)),
            _ if inline_download => {
                let slot = download.get_or_insert_with(|| Box::pin(None));
                slot.set(Some(stream));
            }
            _ => { tokio::spawn(stream); }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::AsyncWriteExt;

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
            let (mut receiver, h2) = classify(receiver).await.unwrap();
            assert_eq!(h2, expected_h2);
            let mut replayed = vec![0; message.len()];
            receiver.read_exact(&mut replayed).await.unwrap();
            assert_eq!(replayed, message);
            transfer.await.unwrap();
        }
    }
}
