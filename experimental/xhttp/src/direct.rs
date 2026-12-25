use super::{Body, BoxError, Endpoint};
use bytes::Bytes;
use h2::{Reason, RecvStream, SendStream, client::{Connection, SendRequest}};
use http_body::{Body as HttpBody, Frame, SizeHint};
use http_body_util::BodyExt;
use hyper::{Request, Response};
use std::future::{Future, poll_fn};
use std::io;
use std::net::SocketAddrV4;
use std::pin::Pin;
use std::sync::{Arc, Mutex as SyncMutex};
use std::task::{Context, Poll, Waker};
use tokio::net::TcpStream;
use tokio::sync::Mutex;
use tokio::task::JoinHandle;
use tokio::time::{Duration, timeout};

pub const CONNECTION_WINDOW: u32 = 512 * 1024;
const MAX_QUEUED_FINAL_FRAME: usize = 16 * 1024;
pub const PACKET_FRAME_LIMIT: usize = 16 * 1024;

pub type UploadFuture = Pin<Box<dyn Future<Output = Result<(), BoxError>> + Send>>;

pub struct DirectH2 {
    address: SocketAddrV4,
    cached: Mutex<Cached>,
    eager_upload: bool,
}

#[derive(Default)]
struct Cached {
    generation: u64,
    peer: Option<Peer>,
}

#[derive(Clone)]
struct Peer {
    sender: SendRequest<Bytes>,
    driver: Option<Arc<UpstreamDriver>>,
}

impl Peer {
    async fn ready(mut self) -> Result<Self, h2::Error> {
        self.sender = self.sender.ready().await?;
        Ok(self)
    }
}

struct UpstreamDriver(SyncMutex<DriverState>);

struct DriverState {
    connection: Option<Connection<TcpStream, Bytes>>,
    waker: Option<Waker>,
}

impl UpstreamDriver {
    fn start(connection: Connection<TcpStream, Bytes>) -> Arc<Self> {
        let handle = Arc::new(Self(SyncMutex::new(DriverState { connection: Some(connection), waker: None })));
        let owner = Arc::clone(&handle);
        tokio::spawn(async move {
            poll_fn(|cx| {
                let mut state = owner.0.lock().unwrap();
                if state.waker.as_ref().is_none_or(|waker| !waker.will_wake(cx.waker())) {
                    state.waker = Some(cx.waker().clone());
                }
                let Some(connection) = &mut state.connection else {
                    state.waker = None;
                    return Poll::Ready(());
                };
                if Pin::new(connection).poll(cx).is_ready() {
                    state.connection = None;
                    state.waker = None;
                    Poll::Ready(())
                } else {
                    Poll::Pending
                }
            }).await;
        });
        handle
    }

    fn drive_ready(&self) {
        let Ok(mut state) = self.0.try_lock() else { return; };
        let DriverState { connection, waker } = &mut *state;
        let (Some(io), Some(owner)) = (connection.as_mut(), waker.as_ref()) else { return; };
        // Keep pending I/O registered with the connection owner. That task
        // remains responsible for progress after this best-effort poll.
        let mut cx = Context::from_waker(owner);
        if Pin::new(io).poll(&mut cx).is_ready() {
            *connection = None;
            owner.wake_by_ref();
        }
    }
}

impl DirectH2 {
    pub fn new(address: SocketAddrV4, eager_upload: bool) -> Self {
        Self { address, cached: Mutex::new(Cached::default()), eager_upload }
    }

    async fn connect_if_needed(&self) -> Result<(u64, Peer), BoxError> {
        let mut cache = self.cached.lock().await;
        if let Some(peer) = &cache.peer {
            return Ok((cache.generation, peer.clone()));
        }
        let socket = Endpoint::connect(self.address).await?;
        let (sender, connection) = h2::client::Builder::new()
            .initial_connection_window_size(CONNECTION_WINDOW)
            .handshake(socket)
            .await?;
        let driver = if self.eager_upload {
            Some(UpstreamDriver::start(connection))
        } else {
            tokio::spawn(async move {
                let _ = connection.await;
            });
            None
        };
        let peer = Peer { sender, driver };
        cache.generation = cache.generation.wrapping_add(1);
        cache.peer = Some(peer.clone());
        Ok((cache.generation, peer))
    }

    async fn ready(&self) -> Result<Peer, BoxError> {
        let (generation, first) = self.connect_if_needed().await?;
        if let Ok(sender) = first.ready().await {
            return Ok(sender);
        }
        let mut cache = self.cached.lock().await;
        if cache.generation == generation {
            cache.peer = None;
        }
        drop(cache);
        let (_, second) = self.connect_if_needed().await?;
        Ok(second.ready().await?)
    }

    pub async fn request(
        &self,
        request: Request<Body>,
        coalesce_packet: bool,
        deferred_upload: Option<&mut Option<UploadFuture>>,
    ) -> Result<Response<Body>, BoxError> {
        let (parts, mut inbound) = request.into_parts();
        let Peer { sender: mut request_sender, driver } = self.ready().await?;
        let first_frame = if coalesce_packet {
            timeout(Duration::from_millis(1), inbound.frame()).await.ok().flatten().transpose()?
        } else {
            None
        };
        let end = first_frame.is_none() && inbound.is_end_stream();
        let (response, mut stream) = request_sender.send_request(Request::from_parts(parts, ()), end)?;
        let done = match first_frame {
            Some(frame) => send_packet_frame(&mut stream, frame, inbound.is_end_stream()).await?,
            None => end,
        };
        if done {
            return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
        }

        let driver = if deferred_upload.is_some() { driver } else { None };
        let mut upload = Box::pin(forward_body_from(inbound, stream, None, move || {
            if let Some(driver) = &driver {
                driver.drive_ready();
            }
        }));
        let mut response = std::pin::pin!(response);
        let (response, upload) = tokio::select! {
            biased;
            result = &mut response => {
                let response = result?;
                let upload = if let Some(deferred) = deferred_upload {
                    *deferred = Some(upload);
                    None
                } else {
                    Some(tokio::spawn(upload))
                };
                (response, upload)
            }
            result = &mut upload => {
                result?;
                (response.await?, None)
            }
        };
        Ok(response.map(|body| Body::Direct(Downstream::new(body, upload))))
    }
}

async fn send_packet_frame(stream: &mut SendStream<Bytes>, frame: Frame<Bytes>, end: bool) -> Result<bool, BoxError> {
    match frame.into_data() {
        Ok(data) if data.len() <= PACKET_FRAME_LIMIT => {
            // Queue the bounded first DATA frame with HEADERS. h2 applies the
            // peer's flow control, and later frames use the streaming path.
            stream.send_data(data, end)?;
            Ok(end)
        }
        Ok(data) => {
            send_chunk(stream, data, end).await?;
            Ok(end)
        }
        Err(frame) => {
            if let Ok(trailers) = frame.into_trailers() {
                stream.send_trailers(trailers)?;
                return Ok(true);
            }
            Ok(false)
        }
    }
}

async fn send_chunk(stream: &mut SendStream<Bytes>, mut chunk: Bytes, end: bool) -> Result<(), BoxError> {
    if end && chunk.len() <= MAX_QUEUED_FINAL_FRAME {
        // The final bounded frame can wait in h2's send queue. The connection
        // task still enforces the peer's flow-control windows while flushing it.
        stream.send_data(chunk, true)?;
        return Ok(());
    }
    if chunk.is_empty() {
        return Ok(());
    }
    stream.reserve_capacity(chunk.len());
    while !chunk.is_empty() {
        let mut available = stream.capacity();
        while available == 0 {
            available = poll_fn(|cx| stream.poll_capacity(cx)).await
                .ok_or_else(|| io::Error::new(io::ErrorKind::BrokenPipe, "upstream closed the request"))??;
        }
        let slice = chunk.split_to(available.min(chunk.len()));
        stream.send_data(slice, end && chunk.is_empty())?;
    }
    Ok(())
}

pub async fn forward_body_from(
    mut inbound: Body,
    mut stream: SendStream<Bytes>,
    mut first: Option<Result<Frame<Bytes>, BoxError>>,
    mut on_frame_queued: impl FnMut(),
) -> Result<(), BoxError> {
    loop {
        let next = match first.take() {
            Some(frame) => Some(frame),
            None => inbound.frame().await,
        };
        let Some(frame) = next else { break; };
        let frame = match frame {
            Ok(frame) => frame,
            Err(error) => {
                stream.send_reset(Reason::CANCEL);
                return Err(error.into());
            }
        };
        let end = inbound.is_end_stream();
        match frame.into_data() {
            Ok(data) => {
                let should_drive = !data.is_empty() && data.len() <= PACKET_FRAME_LIMIT;
                send_chunk(&mut stream, data, end).await?;
                if should_drive {
                    on_frame_queued();
                }
                if end {
                    return Ok(());
                }
            }
            Err(frame) => {
                if let Ok(trailers) = frame.into_trailers() {
                    stream.send_trailers(trailers)?;
                    return Ok(());
                }
            }
        }
    }
    stream.send_data(Bytes::new(), true)?;
    Ok(())
}

pub struct Downstream {
    source: RecvStream,
    upload: Option<JoinHandle<Result<(), BoxError>>>,
    data_done: bool,
}

impl Downstream {
    pub fn new(source: RecvStream, upload: Option<JoinHandle<Result<(), BoxError>>>) -> Self {
        Self { source, upload, data_done: false }
    }
}

impl Drop for Downstream {
    fn drop(&mut self) {
        if !self.source.is_end_stream() {
            if let Some(upload) = &self.upload {
                // The downstream dropped an unfinished response.
                upload.abort();
            }
        }
    }
}

impl HttpBody for Downstream {
    type Data = Bytes;
    type Error = BoxError;

    fn poll_frame(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Result<Frame<Bytes>, BoxError>>> {
        if !self.data_done {
            match std::task::ready!(self.source.poll_data(cx)) {
                Some(Ok(data)) => {
                    self.source.flow_control().release_capacity(data.len())?;
                    return Poll::Ready(Some(Ok(Frame::data(data))));
                }
                Some(Err(error)) => return Poll::Ready(Some(Err(error.into()))),
                None => self.data_done = true,
            }
        }
        match std::task::ready!(self.source.poll_trailers(cx)) {
            Ok(Some(trailers)) => Poll::Ready(Some(Ok(Frame::trailers(trailers)))),
            Ok(None) => Poll::Ready(None),
            Err(error) => Poll::Ready(Some(Err(error.into()))),
        }
    }

    fn is_end_stream(&self) -> bool {
        self.source.is_end_stream()
    }

    fn size_hint(&self) -> SizeHint {
        if self.is_end_stream() { SizeHint::with_exact(0) } else { SizeHint::default() }
    }
}
