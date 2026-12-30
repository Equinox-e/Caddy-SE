#[path="tun_stream.rs"]
mod tun_stream;
use super::{Body, BoxError, Endpoint};
use bytes::Bytes;
use crate::front::{UseH2ForPacket, YieldBeforeCoalescedPacket};
use crate::packet_origin::InlinePacketPool;
use h2::{Reason, RecvStream, SendStream, client::{Connection, SendRequest}};
use http_body::{Body as HttpBody, Frame, SizeHint};
use http_body_util::{BodyExt, Full};
use hyper_util::client::legacy::Client;
use hyper_util::rt::{TokioExecutor, TokioTimer};
use hyper::{Request, Response};
use std::future::{Future, poll_fn};
use std::io;
use crate::origin_io::{OriginAddr, OriginIo};
use std::pin::Pin;
use std::sync::{Arc, LazyLock, Mutex as SyncMutex};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::task::{Context, Poll, Waker};
#[cfg(test)]
use tokio::net::TcpStream;
use tokio::sync::Mutex;
use tokio::task::JoinHandle;
use tokio::time::{Duration, timeout};

pub const CONNECTION_WINDOW: u32 = 512 * 1024;

// This pool is used only for the local XHTTP upstream. Peers still
// share the exact same connection credit. No changes on the public
// listener or the gRPC pool. Opt out for the original late promotion.
static INITIAL_XHTTP: LazyLock<u32> = LazyLock::new(|| {
    match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_INITIAL_KIB").as_deref() {
        Ok("256") => 256 * 1024,
        Ok("512") => CONNECTION_WINDOW,
        Ok("1024") => 1024 * 1024,
        Ok("2048") => 2048 * 1024,
        Ok("4096") => 4096 * 1024,
        _ => 0,
    }
});
const MAX_QUEUED_FINAL_FRAME: usize = 16 * 1024;
// Do not sleep, delay a flush after Pending, or assume send credit.
// This bounds additional work even if a long stream is continuously ready.
static READY_ORIGIN_FRAMES: LazyLock<usize> = LazyLock::new(|| {
    match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_READY_FRAMES").as_deref() {
        Ok("4") => 4,
        Ok("8") => 8,
        _ => 2,
    }
});
fn response_credit(value: Option<&str>) -> Option<u32> {
    match value {
        Some("32") => Some(32 * 1024),
        Some("128") => Some(128 * 1024),
        Some("256") => Some(256 * 1024),
        Some("512") => Some(CONNECTION_WINDOW),
        _ => None,
    }
}
static GRPC_CREDIT: LazyLock<Option<u32>> = LazyLock::new(|| {
    response_credit(std::env::var("CADDY_SE_EXPERIMENT_H2_GRPC_KIB").ok().as_deref())
});
static GRPC_BATCH: LazyLock<bool> = LazyLock::new(|| {
    std::env::var("CADDY_SE_EXPERIMENT_H2_GRPC_BATCH").is_ok_and(|v|v=="1")
});
// Larger windows can reduce control-only writes, even for streams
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
pub const PACKET_FRAME_LIMIT: usize = 16 * 1024;

pub type UploadFuture = Pin<Box<dyn Future<Output = Result<(), BoxError>> + Send>>;

static XHTTP_PEERS: LazyLock<usize> = LazyLock::new(|| {
    match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_PEERS").as_deref() {
        Ok("2") => 2,
        Ok("4") => 4,
        Ok("8") => 8,
        Ok("16") => 16,
        _ => 1,
    }
});

#[derive(Clone, Copy)]
pub(crate) struct UpstreamShard(usize);

impl UpstreamShard {
    pub(crate) fn for_frontend() -> Option<Self> {
        static NEXT: AtomicUsize = AtomicUsize::new(0);
        let peers = *XHTTP_PEERS;
        (peers > 1).then(|| Self(NEXT.fetch_add(1, Ordering::Relaxed) % peers))
    }
}

pub struct DirectH2 {
    address: OriginAddr,
    cached: Vec<Mutex<Cached>>,
    rotate_long: bool,
    next_long: AtomicUsize,
    eager_upload: bool,
    contiguous_origin_data: Option<u16>,
    ready_upload_pair: UploadPairMode,
    inline_origin: bool,
    promote_receive_window: bool,
    promote_origin_window_256: bool,
    batch_origin_credit: Option<bool>,
    packet_http1: Option<PacketHttp1>,
}

struct PacketHttp1 {
    client: PacketClient,
    authority: http::uri::Authority,
    skip_h2_ready: bool,
}

enum PacketClient {
    Legacy(Client<Endpoint, Full<Bytes>>),
    Inline(Arc<InlinePacketPool>),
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

    fn into_request_parts(self) -> (SendRequest<Bytes>, Option<Arc<UpstreamDriver>>) {
        if let Some(driver) = &self.driver {
            driver.resume_background(None);
        }
        (self.sender, self.driver)
    }

    async fn into_same_task_request_parts(self) -> (SendRequest<Bytes>, Option<Arc<UpstreamDriver>>) {
        if let Some(driver) = &self.driver {
            poll_fn(|cx| {
                driver.resume_background(Some(cx.waker()));
                Poll::Ready(())
            }).await;
        }
        (self.sender, self.driver)
    }
}

struct UpstreamDriver {
    state: SyncMutex<DriverState>,
    write_only_flush: bool,
    inline_origin: bool,
}

struct DriverState {
    connection: Option<Connection<OriginIo, Bytes>>,
    waker: Option<Waker>,
    lease: Option<InlineLeaseState>,
    generation: u64,
}

struct InlineLeaseState {
    deferred: bool,
    generation: u64,
    waker: Option<Waker>,
}

#[derive(Clone)]
pub(crate) struct InlineOrigin(Arc<UpstreamDriver>);

pub(crate) struct InlineOriginLease {
    driver: Arc<UpstreamDriver>,
    generation: u64,
    needs_full_poll: bool,
}

impl InlineOrigin {
    pub(crate) fn claim(self) -> Option<InlineOriginLease> {
        let generation = {
            let mut state = self.0.state.lock().unwrap();
            if state.connection.is_none() || state.lease.is_some() {
                return None;
            }
            state.generation = state.generation.wrapping_add(1);
            let generation = state.generation;
            state.lease = Some(InlineLeaseState { generation, waker: None, deferred: false });
            generation
        };
        Some(InlineOriginLease { driver: self.0, generation, needs_full_poll: true })
    }
}

impl InlineOriginLease {
    #[cfg(test)]
    pub(crate) fn poll(&mut self, cx: &mut Context<'_>) -> Poll<()> {
        self.poll_exchange(cx, None)
    }

    // Some(false) begins a pass, Some(true) completes its deferred write.
    pub(crate) fn poll_exchange(&mut self, cx: &mut Context<'_>, mut phase: Option<&mut bool>) -> Poll<()> {
        let mut state = self.driver.state.lock().unwrap();
        let DriverState { connection, lease, waker, .. } = &mut *state;
        let Some(active) = lease.as_mut().filter(|lease| lease.generation == self.generation) else {
            return Poll::Ready(());
        };
        let Some(io) = connection.as_mut() else { return Poll::Ready(()); };
        static LEASE_WRITE_ONLY: LazyLock<bool> = LazyLock::new(|| {
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_LEASE_WRITE_ONLY").is_some_and(|mode| mode == "1")
        });
        let same_reader = active.waker.as_ref().is_some_and(|waker| waker.will_wake(cx.waker()));
        if !same_reader {
            active.waker = Some(cx.waker().clone());
        }

        // Preserve the registered reader. Alternate with a full poll to process
        // connection maintenance, and use a full poll immediately on new input.
        static MERGE: LazyLock<bool> = LazyLock::new(|| {
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_MERGE_LEASE_WRITE").is_some_and(|v| v == "1")
        });
        let finishing = phase.as_deref() == Some(&true);
        if finishing && !active.deferred && same_reader {
            // drive_ready already polled the origin with this lease's waker.
            self.needs_full_poll = true;
            static REPORTED: std::sync::Once = std::sync::Once::new();
            REPORTED.call_once(|| eprintln!("merged a leased write poll with a queued XHTTP upload"));
            return Poll::Pending;
        }
        active.deferred = false;
        let try_write_only = *LEASE_WRITE_ONLY && same_reader && !self.needs_full_poll
            && tokio::task::coop::has_budget_remaining();
        let write_poll = try_write_only.then(|| io.try_poll_stream_writes(cx, |socket, cx| {
            if socket.poll_read_ready(cx).is_ready() { return false; }
            if let Some(hint) = phase.as_deref_mut().filter(|_| !finishing && *MERGE) {
                *hint = true;
                active.deferred = true;
                return false;
            }
            true
        }));
        if active.deferred {
            // The caller must complete this pass before yielding to the runtime.
            return Poll::Pending;
        }
        if matches!(write_poll, Some(Ok(true))) {
            self.needs_full_poll = true;
            static REPORTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
            if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                eprintln!("used a write-only poll for a leased XHTTP origin");
            }
            return Poll::Pending;
        }
        self.needs_full_poll = false;
        if matches!(write_poll, Some(Err(_))) || Pin::new(io).poll(cx).is_ready() {
            *connection = None;
            if let Some(owner) = waker {
                owner.wake_by_ref();
            }
            Poll::Ready(())
        } else {
            Poll::Pending
        }
    }
}

impl Drop for InlineOriginLease {
    fn drop(&mut self) {
        let mut state = self.driver.state.lock().unwrap();
        if state.lease.as_ref().is_some_and(|lease| lease.generation == self.generation) {
            state.lease = None;
            if let Some(owner) = &state.waker {
                owner.wake_by_ref();
            }
        }
    }
}

impl UpstreamDriver {
    fn start(connection: Connection<OriginIo, Bytes>, inline_origin: bool) -> Arc<Self> {
        let handle = Arc::new(Self {
            state: SyncMutex::new(DriverState {
                connection: Some(connection), waker: None, lease: None, generation: 0,
            }),
            inline_origin,
            write_only_flush: std::env::var_os("CADDY_SE_EXPERIMENT_UPSTREAM_FLUSH")
                .is_some_and(|mode| mode == "1"),
        });
        let owner = Arc::clone(&handle);
        tokio::spawn(async move {
            poll_fn(|cx| {
                let mut state = owner.state.lock().unwrap();
                if state.waker.as_ref().is_none_or(|waker| !waker.will_wake(cx.waker())) {
                    state.waker = Some(cx.waker().clone());
                }
                if state.connection.is_some()
                    && state.lease.as_ref().is_some_and(|lease| lease.waker.is_some())
                {
                    return Poll::Pending;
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

    fn resume_background(&self, current: Option<&Waker>) {
        if !self.inline_origin {
            return;
        }
        let mut state = self.state.lock().unwrap();
        if current.is_some_and(|current| {
            state.lease.as_ref().and_then(|lease| lease.waker.as_ref())
                .is_some_and(|owner| owner.will_wake(current))
        }) {
            drop(state);
            static REPORTED: std::sync::Once = std::sync::Once::new();
            REPORTED.call_once(|| eprintln!("retained the XHTTP origin lease for its registered task"));
            return;
        }
        if state.lease.take().is_some() {
            static REVOKED: std::sync::Once = std::sync::Once::new();
            REVOKED.call_once(|| eprintln!("returned the XHTTP origin lease to the background driver"));
            if let Some(owner) = &state.waker {
                owner.wake_by_ref();
            }
        }
    }

    fn drive_ready(&self) {
        let Ok(mut state) = self.state.try_lock() else { return; };
        let DriverState { connection, waker, lease, .. } = &mut *state;
        let active_waker = lease.as_ref().and_then(|lease| lease.waker.as_ref()).or(waker.as_ref());
        let (Some(io), Some(owner)) = (connection.as_mut(), active_waker) else { return; };
        // Keep pending I/O registered with the task that owns the next full poll.
        let mut cx = Context::from_waker(owner);
        let flushed = self.write_only_flush.then(|| {
            io.try_poll_stream_writes(&mut cx, |socket, cx| {
                // The reactor may have readied the socket since the owner last
                // ran. In that case process input and control frames as usual.
                tokio::task::coop::has_budget_remaining() && socket.poll_read_ready(cx).is_pending()
            })
        });
        let finished = match flushed {
            Some(Ok(true)) => false,
            Some(Err(_)) => true,
            _ => Pin::new(io).poll(&mut cx).is_ready(),
        };
        if finished {
            *connection = None;
            owner.wake_by_ref();
            if lease.is_some() {
                if let Some(background) = waker {
                    background.wake_by_ref();
                }
            }
        } else if let Some(active) = lease.as_mut() {
            active.deferred = false;
        }
    }
}

fn grpc_prefix(unix: bool, eager: bool, hint: Option<&str>) -> Option<u16> {
    match (unix, eager, hint) {
        (true, false, Some("1")) => Some(0),
        (true, false, Some("2")) => Some(512),
        _ => None,
    }
}

impl DirectH2 {
    pub fn new(address: impl Into<OriginAddr>, eager_upload: bool) -> Self {
        let address = address.into();
        let inline_origin = eager_upload && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_INLINE_ORIGIN")
            .is_some_and(|mode| mode == "1");
        let promote_receive_window = eager_upload && std::env::var("CADDY_SE_EXPERIMENT_STREAM_WINDOW")
            .is_ok_and(|value| value == "1");
        let batch_origin_credit = eager_upload.then(|| {
            match std::env::var("CADDY_SE_EXPERIMENT_BATCH_ORIGIN_CREDIT").as_deref() {
                Ok("1") => Some(true),
                Ok("2") => Some(false),
                _ => None,
            }
        }).flatten();
        let packet_http1 = eager_upload.then(|| std::env::var("CADDY_SE_EXPERIMENT_PACKET_H1").ok()).flatten()
            .and_then(|mode| match mode.as_str() {
                "1" => Some(PacketHttp1::new(address.clone(), false)),
                "2" | "3" => Some(PacketHttp1::new(address.clone(), true)),
                _ => None,
            });
        let peer_count = if eager_upload { *XHTTP_PEERS } else { 1 };
        let local_prefix = grpc_prefix(matches!(&address, OriginAddr::Unix(_)), eager_upload,
            std::env::var("CADDY_SE_EXPERIMENT_GRPC_BLOCK").ok().as_deref());
        let cached = (0..peer_count).map(|_| Mutex::new(Cached::default())).collect();
        Self {
            address,
            cached,
            rotate_long: eager_upload && std::env::var("CADDY_SE_EXPERIMENT_XHTTP_ROTATE_LONG").is_ok_and(|v| v=="1"),
            next_long: AtomicUsize::new(0),
            eager_upload,
            ready_upload_pair: if eager_upload {
                match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_READY_UPLOAD_PAIR").as_deref() {
                    Ok("1") => UploadPairMode::Immediate,
                    Ok("2") => UploadPairMode::ResumePending,
                    _ => UploadPairMode::Disabled,
                }
            } else {
                UploadPairMode::Disabled
            },
            contiguous_origin_data: match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_CONTIGUOUS_ORIGIN_DATA").as_deref() {
                Ok("2") if eager_upload => Some(512),
                Ok("1") if eager_upload => Some(0),
                _ => local_prefix,
            },
            inline_origin,
            promote_receive_window,
            promote_origin_window_256: promote_receive_window
                && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_ORIGIN_WINDOW_256")
                    .is_some_and(|mode| mode == "1"),
            batch_origin_credit,
            packet_http1,
        }
    }

    async fn connect_if_needed(&self, cache: &Mutex<Cached>) -> Result<(u64, Peer), BoxError> {
        let mut cache = cache.lock().await;
        if let Some(peer) = &cache.peer {
            return Ok((cache.generation, peer.clone()));
        }
        let socket = Endpoint::connect(self.address.clone()).await?;
        let mut builder = h2::client::Builder::new();
        if self.eager_upload && self.promote_origin_window_256 && *INITIAL_XHTTP != 0 {
            builder.initial_window_size(*INITIAL_XHTTP);
        }
        // The non-eager pool handles long gRPC responses on one local peer.
        // Leave the connection window unchanged regardless of the stream count.
        if !self.eager_upload {
            if let Some(size) = *GRPC_CREDIT {
                builder.initial_window_size(size);
                static USED: std::sync::Once = std::sync::Once::new();
                USED.call_once(|| eprintln!("gRPC origin credit {}",size));
            }
        }
        let credit = if self.eager_upload {
            let base = if self.promote_origin_window_256 && *INITIAL_XHTTP > CONNECTION_WINDOW {
                (*INITIAL_XHTTP).min(2 * CONNECTION_WINDOW)
            } else { CONNECTION_WINDOW };
            pool_credit(XHTTP_POOL.as_deref(),base)
        } else {
            *GRPC_POOL
        };
        let (sender, connection) = builder
            .initial_connection_window_size(credit)
            .contiguous_default_data(self.contiguous_origin_data)
            .pack_ready_origin()
            .handshake(socket)
            .await?;
        let driver = if self.eager_upload {
            Some(UpstreamDriver::start(connection, self.inline_origin))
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

    async fn ready(&self, cache: &Mutex<Cached>) -> Result<Peer, BoxError> {
        let (generation, first) = self.connect_if_needed(cache).await?;
        if let Ok(sender) = first.ready().await {
            return Ok(sender);
        }
        {
            let mut cached = cache.lock().await;
            if cached.generation == generation {
                cached.peer = None;
            }
        }
        let (_, second) = self.connect_if_needed(cache).await?;
        Ok(second.ready().await?)
    }

    pub async fn request(
        &self,
        request: Request<Body>,
        coalesce_packet: bool,
        long_xhttp_post: bool,
        deferred_upload: Option<&mut Option<UploadFuture>>,
    ) -> Result<Response<Body>, BoxError> {
        static SHARED_ORIGIN_LEASE: LazyLock<bool> = LazyLock::new(|| {
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_SHARED_ORIGIN_LEASE")
                .is_some_and(|mode| mode == "1")
        });
        let preserve_same_task_lease = *SHARED_ORIGIN_LEASE && self.inline_origin;
        let two_data = coalesce_packet && *crate::TWO_PACKET_DATA &&
            request.headers().get(http::header::CONTENT_LENGTH)
                .and_then(|v| v.to_str().ok()?.parse::<usize>().ok())
                .is_some_and(|n| n > PACKET_FRAME_LIMIT && n <= 2 * PACKET_FRAME_LIMIT);
        let route = match request.body() {
            Body::Direct(d) => d.route,
            _ => None,
        };
        if route.is_some() {
            static SEEN: std::sync::Once = std::sync::Once::new();
            SEEN.call_once(|| eprintln!("inline routing metadata used"));
        }
        static PAIR_H1: LazyLock<bool> = LazyLock::new(||
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_PAIR_H1").is_some_and(|v| v=="1"));
        let packet_http1 = self.packet_http1.as_ref().filter(|_| !two_data || *PAIR_H1)
            .filter(|_| route.map_or_else(|| request.extensions().get::<UseH2ForPacket>().is_none(), |m| !m.prefer_h2));
        let (parts, mut inbound) = request.into_parts();
        let shard = route.map_or_else(|| parts.extensions.get::<UpstreamShard>().map_or(0, |s| s.0), |m| m.shard as usize);
        // Allocate on demand only. Never change affinity for gRPC or
        // packet-up. A single upload and its response share one peer.
        let cache = if long_xhttp_post && !coalesce_packet && self.rotate_long {
            let idx = self.next_long.fetch_add(1, Ordering::Relaxed) % self.cached.len();
            static LIVE: std::sync::Once = std::sync::Once::new();
            LIVE.call_once(|| eprintln!("using bounded long XHTTP distribution"));
            &self.cached[idx]
        } else {
            self.cached.get(shard).unwrap_or(&self.cached[0])
        };
        let h1_only_until_classified = coalesce_packet && packet_http1
            .is_some_and(|http1| http1.skip_h2_ready);
        let held_peer = if h1_only_until_classified { None } else { Some(self.ready(cache).await?) };
        static TURN: LazyLock<u8> = LazyLock::new(|| match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_PAIR_TURN").as_deref() {
            Ok("1")=>1, Ok("2")=>2, _=>0,
        });
        let turn=if two_data { *TURN } else { 0 };
        let deadline=(turn==2).then(||tokio::time::Instant::now()+Duration::from_millis(1));
        let mut yielded=false;
        macro_rules! read_pair_frame {
            ($stage:expr) => {{
                let mut initial=true;
                let next=poll_fn(|cx| {
                    let result=Pin::new(&mut inbound).poll_frame(cx);
                    if initial {
                        initial=false;
                        if result.is_pending(){pair_stat($stage);}
                    }
                    if result.is_pending() && turn==1 && !yielded {
                        yielded=true;
                        cx.waker().wake_by_ref();
                        return Poll::Pending;
                    }
                    if result.is_pending() && turn==2 {return Poll::Pending;}
                    Poll::Ready(result)
                });
                match deadline {
                    Some(end)=>tokio::time::timeout_at(end,next).await.unwrap_or(Poll::Pending),
                    None=>next.await,
                }
            }}
        }
        let first_frame = if two_data {
            pair_stat(0);
            static SELECTED: std::sync::Once = std::sync::Once::new();
            SELECTED.call_once(|| eprintln!("selected two-frame XHTTP packet"));
            match read_pair_frame!(1) {
                Poll::Ready(frame) => frame.transpose()?,
                Poll::Pending => None,
            }
        } else if coalesce_packet {
            timeout(Duration::from_millis(1), inbound.frame()).await.ok().flatten().transpose()?
        } else {
            None
        };
        let request = Request::from_parts(parts, ());
        let first_frame = match first_frame {
            Some(frame) if inbound.is_end_stream() => match frame.into_data() {
                Ok(data) if data.len() <= PACKET_FRAME_LIMIT => {
                    if let Some(http1) = packet_http1.filter(|_| !two_data && PacketHttp1::accepts(&request, data.len()))
                    {
                        return http1.send(request, data).await;
                    }
                    let peer = match held_peer {
                        Some(peer) => peer,
                        None => self.ready(cache).await?,
                    };
                    // The inline short request is about to make origin runnable.
                    // Give its parent connection one chance to consume long DATA first.
                    if route.map_or_else(|| request.extensions().get::<YieldBeforeCoalescedPacket>().is_some(), |m| m.yield_first) && !data.is_empty() {
                        static REPORTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
                        if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                            eprintln!("yielded before sending one coalesced XHTTP packet");
                        }
                        tokio::task::yield_now().await;
                    }
                    let (mut sender, _) = if preserve_same_task_lease {
                        peer.into_same_task_request_parts().await
                    } else {
                        peer.into_request_parts()
                    };
                    let response = sender.send_complete_request(request, Some(data))?;
                    return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
                }
                Ok(mut data) if two_data && data.len() > PACKET_FRAME_LIMIT
                    && data.len() <= 2 * PACKET_FRAME_LIMIT
                    && PacketHttp1::accepts(&request, data.len()) => {
                    let first=data.split_to(PACKET_FRAME_LIMIT);
                    let peer=match held_peer {
                        Some(peer)=>peer,
                        None=>self.ready(cache).await?,
                    };
                    let (mut sender,_)=peer.into_request_parts();
                    let response=sender.send_complete_pair(request,first,data)?;
                    pair_stat(3);
                    pair_stat(4);
                    static HIT: std::sync::Once=std::sync::Once::new();
                    HIT.call_once(|| eprintln!("batched two XHTTP packet DATA"));
                    return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body,None))));
                }
                Ok(data) => Some(Frame::data(data)),
                Err(frame) => Some(frame),
            },
            frame => frame,
        };
        static BATCH: LazyLock<bool> = LazyLock::new(||
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_BATCH_POST").is_some_and(|v| v == "1"));
        let check_second = two_data && first_frame.as_ref().and_then(|f| f.data_ref())
            .is_some_and(|d| d.len() <= PACKET_FRAME_LIMIT) && !inbound.is_end_stream();
        let first_end = inbound.is_end_stream();
        let mut pending_frame = None;
        let mut finish_empty = false;
        if check_second && *BATCH {
            match read_pair_frame!(2) {
                Poll::Ready(Some(Ok(frame))) if inbound.is_end_stream()
                    && frame.data_ref().is_some_and(|data| data.len() <= PACKET_FRAME_LIMIT) => {
                    let first = first_frame.unwrap().into_data().unwrap();
                    let last = frame.into_data().unwrap();
                    pair_stat(3);
                    if let Some(http1) = packet_http1.filter(|_| PacketHttp1::accepts_pair(&request, &first, &last)) {
                        static HIT: std::sync::Once = std::sync::Once::new();
                        HIT.call_once(|| eprintln!("complete XHTTP pair via packet H1"));
                        pair_stat(4);
                        let data = PacketHttp1::join(first, last);
                        return http1.send(request, data).await;
                    }
                    let peer = match held_peer {
                        Some(peer) => peer,
                        None => self.ready(cache).await?,
                    };
                    let (mut request_sender, _) = peer.into_request_parts();
                    let response = request_sender.send_complete_pair(request, first, last)?;
                    static BATCHED: std::sync::Once = std::sync::Once::new();
                    BATCHED.call_once(|| eprintln!("batched two XHTTP packet DATA"));
                    return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
                }
                Poll::Ready(Some(item)) => pending_frame = Some(item),
                Poll::Ready(None) => finish_empty = true,
                Poll::Pending => {}
            }
        }
        let peer = match held_peer {
            Some(peer) => peer,
            None => self.ready(cache).await?,
        };
        let headers_only = first_frame.is_none() && inbound.is_end_stream();
        let (mut request_sender, driver) = if preserve_same_task_lease && headers_only && request.method() == http::Method::GET {
            peer.into_same_task_request_parts().await
        } else {
            peer.into_request_parts()
        };
        if headers_only {
            let response = request_sender.send_complete_request(request, None)?;
            return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
        }

        let tun=if !self.eager_upload && !coalesce_packet && !long_xhttp_post
            && first_frame.is_none() && pending_frame.is_none() && !finish_empty {
                tun_stream::select(&request)
            } else {None};
        let permit=tun.as_ref().map(|t|t.permit());
        let (response, mut stream) = request_sender.send_request(request, false)?;
        let done = match first_frame {
            Some(frame) => send_packet_frame(&mut stream, frame, first_end).await?,
            None => false,
        };
        if finish_empty {
            stream.send_data(Bytes::new(), true)?;
        }
        if done || finish_empty {
            return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
        }
        if check_second && !*BATCH {
            match poll_fn(|cx| Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))).await {
                Poll::Ready(Some(Ok(frame))) if inbound.is_end_stream()
                    && frame.data_ref().is_some_and(|data| data.len() <= PACKET_FRAME_LIMIT) => {
                    send_packet_frame(&mut stream, frame, true).await?;
                    static HIT: std::sync::Once = std::sync::Once::new();
                    HIT.call_once(|| eprintln!("queued second XHTTP packet DATA"));
                    return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
                }
                Poll::Ready(Some(item)) => pending_frame = Some(item),
                Poll::Ready(None) => {
                    stream.send_data(Bytes::new(), true)?;
                    return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
                }
                Poll::Pending => {}
            }
        }
        let driver = if deferred_upload.is_some() { driver } else { None };
        let inline_origin = if self.inline_origin && long_xhttp_post {
            driver.clone().map(InlineOrigin)
        } else {
            None
        };
        let ready_upload_pair = if long_xhttp_post && driver.is_some() {
            self.ready_upload_pair
        } else {
            UploadPairMode::Disabled
        };
        let mut upload = Box::pin(forward_body(inbound, stream, pending_frame, None, ready_upload_pair, tun, move || {
            if let Some(driver) = &driver {
                driver.drive_ready();
            }
        }));
        let mut response = std::pin::pin!(response);
        let (mut response, upload) = tokio::select! {
            biased;
            result = &mut response => {
                let response = result?;
                if let Some(key)=permit.as_ref().filter(|_|!response.body().is_end_stream()){
                    tun_stream::Reader::accept(key,&response);
                }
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
        if let Some(candidate) = inline_origin {
            // A second request restores the background driver before sending HEADERS.
            if request_sender.num_active_streams() == 1 && !response.body().is_end_stream() {
                response.extensions_mut().insert(candidate);
            }
        }
        static JOIN: LazyLock<u8> = LazyLock::new(|| {
            match std::env::var("CADDY_SE_EXPERIMENT_H2_JOIN_UPDATES").as_deref() {
                Ok("1") => 1,
                Ok("2") => 2,
                Ok("3") => 3,
                _ => 0,
            }
        });
        // Only origin response streams. The public connection is unaffected.
        let mask = if self.eager_upload { 2 } else { 1 };
        if (*JOIN & mask) != 0 && !response.body().is_end_stream() {
            response.body_mut().join_origin_updates();
        }
        if !self.eager_upload && !long_xhttp_post && *GRPC_BATCH {
            response.body_mut().batch_window_updates_balanced();
            static USED: std::sync::Once = std::sync::Once::new();
            USED.call_once(|| eprintln!("gRPC origin balanced updates"));
        }
        if long_xhttp_post {
            let receive = response.body_mut();
            if self.promote_origin_window_256 {
                if !self.eager_upload || *INITIAL_XHTTP == 0 {
                    receive.promote_stream_window_256();
                }
                static REPORTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
                if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                    eprintln!("XHTTP origin stream window policy active");
                }
            } else if self.promote_receive_window {
                receive.promote_stream_window();
            }
            match self.batch_origin_credit {
                Some(true) => receive.batch_window_updates(),
                Some(false) => receive.batch_window_updates_balanced(),
                None => {}
            }
        }
        Ok(response.map(|body| Body::Direct(Downstream::new(body, upload))))
    }
}

impl PacketHttp1 {
    fn new(address: impl Into<OriginAddr>, skip_h2_ready: bool) -> Self {
        let address = address.into();
        let authority = address.to_string().parse().expect("valid local authority");
        let client = if std::env::var_os("CADDY_SE_EXPERIMENT_PACKET_H1_INLINE")
            .is_some_and(|mode| mode == "1")
        {
            PacketClient::Inline(InlinePacketPool::new(address))
        } else {
            PacketClient::Legacy(Client::builder(TokioExecutor::new())
                .pool_timer(TokioTimer::new())
                .pool_idle_timeout(Duration::from_secs(120))
                .pool_max_idle_per_host(8)
                .retry_canceled_requests(false)
                .build(Endpoint(address)))
        };
        Self {
            client,
            authority,
            skip_h2_ready,
        }
    }

    // The caller already classified a numbered POST, observed end of stream,
    // and owns both DATA frames. Never wait here or retry a transmitted POST.
    fn accepts_pair(req: &Request<()>, a: &Bytes, b: &Bytes) -> bool {
        use http::header::{EXPECT, TRAILER, TRANSFER_ENCODING, CONNECTION, UPGRADE};
        let n = a.len() + b.len();
        req.method() == http::Method::POST && n > PACKET_FRAME_LIMIT
            && a.len() <= PACKET_FRAME_LIMIT && b.len() <= PACKET_FRAME_LIMIT
            && [EXPECT, TRAILER, TRANSFER_ENCODING, CONNECTION, UPGRADE].iter()
                .all(|name| !req.headers().contains_key(name))
            && Self::accepts(req, n)
    }

    fn join(first: Bytes, last: Bytes) -> Bytes {
        let mut joined = Vec::with_capacity(first.len() + last.len());
        joined.extend_from_slice(&first);
        joined.extend_from_slice(&last);
        Bytes::from(joined)
    }

    fn accepts(request: &Request<()>, bytes: usize) -> bool {
        let headers = request.headers();
        let mut lengths = headers.get_all(http::header::CONTENT_LENGTH).iter();
        let size = lengths.next().and_then(|value| value.to_str().ok()?.parse::<usize>().ok());
        request.uri().authority().is_some()
            && !headers.contains_key(http::header::TE)
            && size == Some(bytes)
            && lengths.next().is_none()
    }

    async fn send(&self, mut request: Request<()>, data: Bytes) -> Result<Response<Body>, BoxError> {
        let mut uri = request.uri().clone().into_parts();
        let host = http::HeaderValue::from_str(
            uri.authority.as_ref().expect("eligible packet has authority").as_str(),
        )?;
        *request.version_mut() = http::Version::HTTP_11;
        request.headers_mut().insert(http::header::HOST, host);
        let mut request = request.map(|()| Full::new(data));
        let response = match &self.client {
            PacketClient::Legacy(client) => {
                // Use the fixed endpoint as the pool key, preserving the original Host.
                uri.authority = Some(self.authority.clone());
                *request.uri_mut() = http::Uri::from_parts(uri)?;
                client.request(request).await?
            }
            PacketClient::Inline(pool) => {
                // The directly connected HTTP/1 sender uses origin-form.
                let path = uri.path_and_query.as_ref().map_or("/", |path| path.as_str());
                *request.uri_mut() = path.parse()?;
                pool.request(request).await?
            }
        };
        Ok(response.map(Body::Incoming))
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
    if stream.try_send_reserved(&mut chunk, end)? {
        return Ok(());
    }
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
    inbound: Body,
    stream: SendStream<Bytes>,
    first: Option<Result<Frame<Bytes>, BoxError>>,
    terminal_wait: Option<crate::tail_clock::TerminalWait<'_>>,
    on_frame_queued: impl FnMut(),
) -> Result<(), BoxError> {
    forward_body(inbound, stream, first, terminal_wait, UploadPairMode::Disabled, None, on_frame_queued).await
}

fn poll_armed_body(
    upload: bool,
    inbound: &mut Body,
    stream: &mut SendStream<Bytes>,
    cx: &mut Context<'_>,
    on_frame_queued: &mut impl FnMut(),
) -> Poll<Result<Option<Result<Frame<Bytes>, BoxError>>, BoxError>> {
    if let Body::Direct(body) = inbound {
        if !body.finished && !body.data_done {
            match std::task::ready!(body.source.poll_data_releasing_and_arming(cx, true)) {
                Some(Ok((mut data, end, armed))) => {
                    body.finished = end;
                    if armed && !end && !data.is_empty() && data.len() <= PACKET_FRAME_LIMIT
                        && stream.try_send_reserved(&mut data, false)?
                    {
                        // The receive waker was installed while holding the input lock.
                        // Send and yield in this same poll, without awaiting send credit.
                        static REPORTED: std::sync::Once = std::sync::Once::new();
                        if upload {
                            static UPLOAD: std::sync::Once = std::sync::Once::new();
                            UPLOAD.call_once(|| eprintln!("armed the next XHTTP upload read with DATA"));
                            #[cfg(test)]
                            UPLOAD_HITS.with(|n| n.set(n.get()+1));
                        } else {
                            REPORTED.call_once(|| eprintln!("armed the next inline XHTTP response read with DATA"));
                        }
                        on_frame_queued();
                        return Poll::Pending;
                    }
                    return Poll::Ready(Ok(Some(Ok(Frame::data(data)))));
                }
                Some(Err(error)) => return Poll::Ready(Ok(Some(Err(error.into())))),
                None => body.data_done = true,
            }
        }
    }
    Pin::new(inbound).poll_frame(cx).map(Ok)
}

async fn forward_body(
    mut inbound: Body,
    mut stream: SendStream<Bytes>,
    mut first: Option<Result<Frame<Bytes>, BoxError>>,
    mut terminal_wait: Option<crate::tail_clock::TerminalWait<'_>>,
    ready_upload_pair: UploadPairMode,
    mut tun: Option<Box<tun_stream::Reader>>,
    mut on_frame_queued: impl FnMut(),
) -> Result<(), BoxError> {
    static ARM_ORIGIN_RESPONSE: LazyLock<bool> = LazyLock::new(|| {
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_ARM_ORIGIN_RESPONSE")
            .is_some_and(|mode| mode == "1")
    });
    static ARM_UPLOAD: LazyLock<bool> = LazyLock::new(|| {
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_ARM_UPLOAD").is_some_and(|v| v == "1")
    });
    // ResumePending is assigned only to an eager, long XHTTP POST with an origin driver.
    // Already queued frames, insufficient credit, trailers and end-of-stream use the normal path.
    let arm_upload = ready_upload_pair == UploadPairMode::ResumePending
        && terminal_wait.is_none()
        && matches!(&inbound, Body::Direct(body) if !body.inline_response)
        && *ARM_UPLOAD;
    if arm_upload {
        static SELECTED: std::sync::Once = std::sync::Once::new();
        SELECTED.call_once(|| eprintln!("upload path selected"));
    }
    let arm_after_data = matches!(&inbound, Body::Direct(body) if body.inline_response)
        && terminal_wait.is_none() && *ARM_ORIGIN_RESPONSE;
    loop {
        let next = match first.take() {
            Some(frame) => Some(frame),
            None if arm_after_data || arm_upload => {
                if arm_upload {
                    static RESUMED: std::sync::Once = std::sync::Once::new();
                    RESUMED.call_once(|| eprintln!("upload path resumed"));
                }
                poll_fn(|cx| poll_armed_body(arm_upload, &mut inbound, &mut stream, cx, &mut on_frame_queued))
                    .await?
            }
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
        let mut end = inbound.is_end_stream();
        match frame.into_data() {
            Ok(data) => {
                let data=if let Some(view)=tun.as_mut() {
                    debug_assert!(first.is_none() && terminal_wait.is_none()
                        && ready_upload_pair==UploadPairMode::Disabled);
                    view.ready(&mut inbound,data,&mut end,&mut first).await
                } else {data};
                let should_drive = !data.is_empty() && (tun.is_some() || data.len() <= PACKET_FRAME_LIMIT);
                // Bound lookahead to the first DATA frame. If another frame
                // arrives, keep it in order for the next iteration.
                if let Some(wait) = terminal_wait.take().filter(|_| should_drive && !end) {
                    tokio::select! {
                        biased;
                        next = inbound.frame() => {
                            first = next;
                            end = first.is_none();
                        }
                        _ = wait.wait() => {}
                    }
                }
                send_chunk(&mut stream, data, end).await?;
                if should_drive {
                    if ready_upload_pair != UploadPairMode::Disabled && !end {
                        // A pending read flushes the first frame before the task
                        // yields. Its existing input waker can then resume the read.
                        // When the first DATA needed the slow path, do not park here forever.
                        // A pending lookahead must return control to the armed receiver.
                        if arm_upload {
                            static FALLBACK: std::sync::Once = std::sync::Once::new();
                            FALLBACK.call_once(|| eprintln!("upload path fallback"));
                        }
                        let next = if ready_upload_pair == UploadPairMode::ResumePending && !arm_upload {
                            let (frame, flushed) = next_frame_or_flush(
                                |cx| Pin::new(&mut inbound).poll_frame(cx),
                                &mut on_frame_queued,
                            ).await;
                            if flushed {
                                if frame.is_none() {
                                    stream.send_data(Bytes::new(), true)?;
                                    return Ok(());
                                }
                                first = frame;
                                continue;
                            }
                            Poll::Ready(frame)
                        } else {
                            poll_fn(|cx| Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))).await
                        };
                        match next {
                            Poll::Pending => {}
                            Poll::Ready(None) => {
                                on_frame_queued();
                                stream.send_data(Bytes::new(), true)?;
                                return Ok(());
                            }
                            Poll::Ready(Some(next)) => {
                                match try_queue_upload_pair(&mut stream, next, inbound.is_end_stream())? {
                                    Some(next) => first = Some(next),
                                    None => {
                                        record_ready_upload_pair();
                                        end = inbound.is_end_stream();
                                        if !end && *READY_ORIGIN_FRAMES > 2 {
                                            // Both of the first frames are queued. Look only
                                            // for *already* readable data with reserved credit.
                                            // When that is exhausted, preserve the next frame
                                            // (including errors and trailers) before flushing.
                                            for _ in 2..*READY_ORIGIN_FRAMES {
                                                let ready = poll_fn(|cx| {
                                                    Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))
                                                }).await;
                                                match ready {
                                                    Poll::Pending => break,
                                                    Poll::Ready(None) => {
                                                        on_frame_queued();
                                                        stream.send_data(Bytes::new(), true)?;
                                                        return Ok(());
                                                    }
                                                    Poll::Ready(Some(frame)) => {
                                                        if let Some(frame) = try_queue_upload_pair(
                                                            &mut stream, frame, inbound.is_end_stream(),
                                                        )? {
                                                            first = Some(frame);
                                                            break;
                                                        }
                                                        static HIT: std::sync::Once = std::sync::Once::new();
                                                        HIT.call_once(|| eprintln!("queued more than two ready XHTTP upload frames"));
                                                        end = inbound.is_end_stream();
                                                        if end { break; }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        }
                    }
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

#[derive(Clone, Copy, PartialEq, Eq)]
enum UploadPairMode {
    Disabled,
    Immediate,
    ResumePending,
}

async fn next_frame_or_flush<T>(
    mut poll_frame: impl FnMut(&mut Context<'_>) -> Poll<T>,
    mut flush: impl FnMut(),
) -> (T, bool) {
    let mut flushed = false;
    poll_fn(|cx| match poll_frame(cx) {
        Poll::Ready(frame) => Poll::Ready((frame, flushed)),
        Poll::Pending => {
            if !flushed {
                flush();
                flushed = true;
            }
            Poll::Pending
        }
    }).await
}

#[cfg(test)]
mod ready_upload_poll_tests {
    use super::*;
    use std::cell::Cell;

    #[test]
    fn pending_upload_flushes_once_and_resumes_with_the_existing_waker() {
        let polls = Cell::new(0);
        let flushes = Cell::new(0);
        let mut next = std::pin::pin!(next_frame_or_flush(
            |_| {
                let count = polls.get() + 1;
                polls.set(count);
                if count < 3 { Poll::Pending } else { Poll::Ready(42) }
            },
            || flushes.set(flushes.get() + 1),
        ));
        let mut cx = Context::from_waker(Waker::noop());
        assert_eq!(next.as_mut().poll(&mut cx), Poll::Pending);
        assert_eq!((polls.get(), flushes.get()), (1, 1));
        assert_eq!(next.as_mut().poll(&mut cx), Poll::Pending);
        assert_eq!((polls.get(), flushes.get()), (2, 1));
        assert_eq!(next.as_mut().poll(&mut cx), Poll::Ready((42, true)));
        assert_eq!((polls.get(), flushes.get()), (3, 1));
    }

    #[test]
    fn immediately_ready_upload_is_returned_without_flushing() {
        let mut next = std::pin::pin!(next_frame_or_flush(|_| Poll::Ready(42), || {
            panic!("ready frame must remain eligible to be queued with the previous frame");
        }));
        let mut cx = Context::from_waker(Waker::noop());
        assert_eq!(next.as_mut().poll(&mut cx), Poll::Ready((42, false)));
    }
}

fn try_queue_upload_pair(
    stream: &mut SendStream<Bytes>,
    next: Result<Frame<Bytes>, BoxError>,
    end: bool,
) -> Result<Option<Result<Frame<Bytes>, BoxError>>, BoxError> {
    let frame = match next {
        Ok(frame) => frame,
        Err(error) => return Ok(Some(Err(error))),
    };
    let mut data = match frame.into_data() {
        Ok(data) => data,
        Err(frame) => return Ok(Some(Ok(frame))),
    };
    if !data.is_empty() && data.len() <= PACKET_FRAME_LIMIT
        && stream.try_send_reserved(&mut data, end)?
    {
        return Ok(None);
    }
    Ok(Some(Ok(Frame::data(data))))
}

fn record_ready_upload_pair() {
    static REPORTED: AtomicBool = AtomicBool::new(false);
    if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
        eprintln!("queued two ready XHTTP upload frames before one origin poll");
    }
}

#[derive(Default, Copy, Clone, PartialEq, Eq, Debug)]
pub(crate) struct RouteMeta {
    shard: u8,
    pub(crate) prefer_h2: bool,
    pub(crate) yield_first: bool,
}

impl RouteMeta {
    pub(crate) fn new(shard: Option<UpstreamShard>) -> Self {
        // Only 1, 2 and 4 upstream pools are supported.
        let shard = shard.map_or(0, |s| u8::try_from(s.0).expect("pool index fits u8"));
        Self { shard, ..Self::default() }
    }

    #[cfg(test)]
    fn from_extensions(ext: &http::Extensions) -> Self {
        Self {
            prefer_h2: ext.get::<UseH2ForPacket>().is_some(),
            yield_first: ext.get::<YieldBeforeCoalescedPacket>().is_some(),
            ..Self::new(ext.get::<UpstreamShard>().copied())
        }
    }
}

pub struct Downstream {
    pub(crate) route: Option<RouteMeta>,
    source: RecvStream,
    upload: Option<JoinHandle<Result<(), BoxError>>>,
    data_done: bool,
    finished: bool,
    inline_response: bool,
}

impl Downstream {
    pub(crate) fn signal_data(
        &mut self,
        signal: Arc<std::sync::atomic::AtomicBool>,
        active_responses: Option<&'static AtomicUsize>,
        mixed_response: Option<Arc<std::sync::atomic::AtomicBool>>,
    ) {
        self.inline_response = true;
        self.source.signal_data(signal, active_responses, mixed_response);
    }

    pub fn new(source: RecvStream, upload: Option<JoinHandle<Result<(), BoxError>>>) -> Self {
        Self { source, upload, data_done: false, finished: false, inline_response: false, route: None }
    }
}

impl Drop for Downstream {
    fn drop(&mut self) {
        if !self.is_end_stream() {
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
        if self.finished {
            return Poll::Ready(None);
        }
        if !self.data_done {
            match std::task::ready!(self.source.poll_data_and_release(cx)) {
                Some(Ok((data, end))) => {
                    self.finished = end;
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
        self.finished || self.source.is_end_stream()
    }

    fn size_hint(&self) -> SizeHint {
        if self.is_end_stream() { SizeHint::with_exact(0) } else { SizeHint::default() }
    }
}

#[cfg(test)]
mod upstream_flush_tests {
    use super::*;


    #[tokio::test(flavor = "current_thread")]
    async fn upstream_cache_reuses_the_peer_within_each_shard() {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let std::net::SocketAddr::V4(address) = listener.local_addr().unwrap() else { unreachable!() };
        let server = tokio::spawn(async move {
            for number in 0..3 {
                let (socket, _) = listener.accept().await.unwrap();
                tokio::spawn(async move {
                    let mut connection = h2::server::handshake(socket).await.unwrap();
                    while let Some(request) = connection.accept().await {
                        let (_, mut reply) = request.unwrap();
                        let response = Response::builder().header("x-lab-peer", number.to_string()).body(()).unwrap();
                        reply.send_response(response, true).unwrap();
                    }
                });
            }
        });
        let mut upstream = DirectH2::new(address, true);
        upstream.cached.resize_with(4, || Mutex::new(Cached::default()));
        timeout(Duration::from_secs(3), async {
            for (shard, peer) in [(0, "0"), (1, "1"), (1, "1"), (0, "0"), (2, "2"), (2, "2")] {
                let request = Request::builder()
                    .uri("http://fixture/transport.js")
                    .extension(UpstreamShard(shard))
                    .body(Body::Empty).unwrap();
                let response = upstream.request(request, false, false, None).await.unwrap();
                assert_eq!(response.headers()["x-lab-peer"], peer);
            }
        }).await.unwrap();
        server.await.unwrap();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn short_post_h1_keeps_authority_path_and_body() {
        use hyper::service::service_fn;
        use hyper_util::rt::TokioIo;
        use std::convert::Infallible;
        use tokio::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = match listener.local_addr().unwrap() {
            std::net::SocketAddr::V4(addr) => addr,
            _ => unreachable!(),
        };
        let server = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let service = service_fn(|request: Request<hyper::body::Incoming>| async {
                assert_eq!(request.version(), http::Version::HTTP_11);
                assert_eq!(request.method(), http::Method::POST);
                assert_eq!(request.headers()[http::header::HOST], "vpn.lab:8443");
                assert_eq!(request.uri().path_and_query().unwrap().as_str(), "/packet/session/1?q=x");
                assert_eq!(request.into_body().collect().await.unwrap().to_bytes(), Bytes::from_static(b"test"));
                Ok::<_, Infallible>(Response::builder().status(201).body(Full::new(Bytes::from_static(b"ok"))).unwrap())
            });
            let _ = hyper::server::conn::http1::Builder::new()
                .serve_connection(TokioIo::new(socket), service).await;
        });
        timeout(Duration::from_secs(3), async {
            let http1 = PacketHttp1::new(address.clone(), true);
            let mut request = Request::builder().method(http::Method::POST)
                .uri("http://vpn.lab:8443/packet/session/1?q=x")
                .header(http::header::CONTENT_LENGTH, "4").body(()).unwrap();
            assert!(PacketHttp1::accepts(&request, 4));
            assert!(!PacketHttp1::accepts(&request, 3));
            request.headers_mut().insert(http::header::TE, http::HeaderValue::from_static("trailers"));
            assert!(!PacketHttp1::accepts(&request, 4));
            request.headers_mut().remove(http::header::TE);
            let response = http1.send(request, Bytes::from_static(b"test")).await.unwrap();
            assert_eq!(response.status(), 201);
            assert_eq!(response.into_body().collect().await.unwrap().to_bytes(), Bytes::from_static(b"ok"));
        }).await.unwrap();
        server.abort();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn fragmented_client_data_is_preserved_when_the_socket_blocks() {
        verify_fragmented_client_data(None).await;
    }

    #[tokio::test(flavor = "current_thread")]
    async fn contiguous_client_data_is_preserved_when_the_socket_blocks() {
        verify_fragmented_client_data(Some(0)).await;
    }

    #[tokio::test(flavor = "current_thread")]
    async fn buffered_prefix_preserves_data_when_the_socket_blocks() {
        verify_fragmented_client_data(Some(512)).await;
    }

    async fn verify_fragmented_client_data(contiguous: Option<u16>) {
        let (client_io, server_io) = tokio::io::duplex(96);
        let (mut client, connection) = h2::client::Builder::new()
            .contiguous_default_data(contiguous).handshake(client_io).await.unwrap();
        let sending = tokio::spawn(connection);
        let (confirm_response, client_confirmed) = tokio::sync::oneshot::channel();
        let receiving = tokio::spawn(async move {
            let mut connection = h2::server::handshake(server_io).await.unwrap();
            let (request, mut response) = connection.accept().await.unwrap().unwrap();
            let mut body = request.into_body();
            let mut received = Vec::new();
            while let Some(data) = tokio::select! {
                biased;
                item = body.data() => item,
                other = connection.accept() => panic!("unexpected stream: {other:?}"),
            } {
                let data = data.unwrap();
                body.flow_control().release_capacity(data.len()).unwrap();
                received.extend_from_slice(&data);
            }
            response.send_response(Response::new(()), true).unwrap();
            tokio::select! {
                confirmed = client_confirmed => confirmed.unwrap(),
                other = connection.accept() => panic!("unexpected stream: {other:?}"),
            }
            received
        });

        timeout(Duration::from_secs(3), async {
            let request = Request::builder().method("POST").uri("http://origin/stream")
                .body(()).unwrap();
            let (response, mut stream) = client.send_request(request, false).unwrap();
            let data = Bytes::from((0..40000).map(|pos| (pos % 251) as u8).collect::<Vec<_>>());
            stream.send_data(data.clone(), true).unwrap();
            assert_eq!(response.await.unwrap().status(), http::StatusCode::OK);
            confirm_response.send(()).unwrap();
            assert_eq!(receiving.await.unwrap(), data.as_ref());
        }).await.unwrap();
        sending.abort();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn client_write_queue_reopens_a_pending_stream_after_the_first_closes() {
        let (client_io, server_io) = tokio::io::duplex(8192);
        let (mut client, connection) = h2::client::Builder::new()
            .initial_max_send_streams(1).handshake(client_io).await.unwrap();
        let request = |path| Request::builder().method("POST").uri(path).body(()).unwrap();
        let (first_response, mut upload) = client.send_request(request("http://origin/first"), false).unwrap();
        let (second_response, _second_upload) = client.clone().send_request(request("http://origin/second"), true).unwrap();
        // Queue the second request before starting the connection driver.
        upload.send_data(Bytes::from_static(b"first body"), true).unwrap();

        let (confirm, confirmed) = tokio::sync::oneshot::channel();
        let origin = tokio::spawn(async move {
            let mut connection = h2::server::Builder::new().max_concurrent_streams(1)
                .handshake::<_, Bytes>(server_io).await.unwrap();
            let (first, mut first_sender) = connection.accept().await.unwrap().unwrap();
            assert_eq!(first.uri().path(), "/first");
            let mut first_body = first.into_body();
            let received = tokio::select! {
                biased;
                data = first_body.data() => data.unwrap().unwrap(),
                other = connection.accept() => panic!("opened another stream too early: {other:?}"),
            };
            assert_eq!(received, Bytes::from_static(b"first body"));
            first_sender.send_response(Response::new(()), true).unwrap();

            let (second, mut second_sender) = connection.accept().await.unwrap().unwrap();
            assert_eq!(second.uri().path(), "/second");
            assert!(second.body().is_end_stream());
            second_sender.send_response(Response::new(()), true).unwrap();
            tokio::select! {
                done = confirmed => done.unwrap(),
                other = connection.accept() => panic!("unexpected stream: {other:?}"),
            }
        });
        let driving = tokio::spawn(connection);
        timeout(Duration::from_secs(3), async {
            assert_eq!(first_response.await.unwrap().status(), http::StatusCode::OK);
            assert_eq!(second_response.await.unwrap().status(), http::StatusCode::OK);
            confirm.send(()).unwrap();
            origin.await.unwrap();
        }).await.unwrap();
        driving.abort();
    }

    #[tokio::test(flavor = "current_thread")]
    async fn guarded_client_flush_sends_data_with_the_owner_parked() {
        let (client_io, server_io) = tokio::io::duplex(64 * 1024);
        let (mut sender, mut connection) = h2::client::handshake(client_io).await.unwrap();
        let (accepted, request_arrived) = tokio::sync::oneshot::channel();
        let server = tokio::spawn(async move {
            let mut connection = h2::server::handshake(server_io).await.unwrap();
            let (request, _response) = connection.accept().await.unwrap().unwrap();
            let mut body = request.into_body();
            accepted.send(()).unwrap();
            tokio::select! {
                biased;
                data = body.data() => data.unwrap().unwrap(),
                extra = connection.accept() => panic!("unexpected stream: {extra:?}"),
            }
        });
        timeout(Duration::from_secs(3), async {
            let armed = poll_fn(|cx| Poll::Ready(connection.try_poll_stream_writes(cx, |_, _| {
                panic!("read wait is unarmed before the first full poll");
            }))).await.unwrap();
            assert!(!armed);

            let request = Request::builder().method("POST").uri("http://origin/stream")
                .body(()).unwrap();
            let (_response, mut body) = sender.send_request(request, false).unwrap();
            tokio::select! {
                arrived = request_arrived => arrived.unwrap(),
                result = &mut connection => panic!("connection closed: {result:?}"),
            }
            body.send_data(Bytes::from_static(b"request DATA"), true).unwrap();
            let guarded = poll_fn(|cx| Poll::Ready(connection.try_poll_stream_writes(cx, |_, _| false)))
                .await.unwrap();
            assert!(!guarded);
            let flushed = poll_fn(|cx| Poll::Ready(connection.try_poll_stream_writes(cx, |_, _| true)))
                .await.unwrap();
            assert!(flushed);
            assert_eq!(server.await.unwrap(), Bytes::from_static(b"request DATA"));
        }).await.unwrap();
    }
}


#[cfg(test)]
mod inline_origin_tests {
    use super::*;
    use tokio::net::TcpListener;

    #[tokio::test]
    async fn inline_origin_returns_to_background_when_a_peer_is_reused() {
        timeout(Duration::from_secs(3), async {
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let address = listener.local_addr().unwrap();
            let server = tokio::spawn(async move {
                let (socket, _) = listener.accept().await.unwrap();
                let mut connection = h2::server::handshake(socket).await.unwrap();
                while let Some(request) = connection.accept().await {
                    let (request, mut response) = request.unwrap();
                    tokio::spawn(async move {
                        let mut inbound = request.into_body();
                        let mut outgoing = response.send_response(Response::new(()), false).unwrap();
                        while let Some(data) = inbound.data().await {
                            let data = data.unwrap();
                            inbound.flow_control().release_capacity(data.len()).unwrap();
                            let end = inbound.is_end_stream();
                            outgoing.send_data(data, end).unwrap();
                            if end {
                                return;
                            }
                        }
                    });
                }
            });
            let socket = OriginIo::Tcp(TcpStream::connect(address).await.unwrap());
            let (sender, connection) = h2::client::handshake(socket).await.unwrap();
            let driver = UpstreamDriver::start(connection, true);
            let mut sender = sender.ready().await.unwrap();
            let request = || Request::post("http://example.test/transport.js/id").body(()).unwrap();

            let (first_response, mut first_send) = sender.send_request(request(), false).unwrap();
            let mut first_body = first_response.await.unwrap().into_body();
            assert_eq!(sender.num_active_streams(), 1);
            let mut lease = InlineOrigin(driver.clone()).claim().unwrap();
            assert!(InlineOrigin(driver.clone()).claim().is_none());

            if std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_MERGE_LEASE_WRITE").is_some_and(|v| v == "1") {
                let mut idle_verified = false;
                poll_fn(|cx| {
                    let mut deferred = false;
                    assert!(lease.poll_exchange(cx, Some(&mut deferred)).is_pending());
                    if !deferred {
                        cx.waker().wake_by_ref();
                        return Poll::Pending;
                    }
                    assert!(driver.state.lock().unwrap().lease.as_ref().unwrap().deferred);
                    if !idle_verified {
                        assert!(lease.poll_exchange(cx, Some(&mut deferred)).is_pending());
                        assert!(!driver.state.lock().unwrap().lease.as_ref().unwrap().deferred);
                        idle_verified = true;
                        cx.waker().wake_by_ref();
                        return Poll::Pending;
                    }
                    first_send.send_data(Bytes::from_static(b"first"), false).unwrap();
                    driver.drive_ready();
                    assert!(!driver.state.lock().unwrap().lease.as_ref().unwrap().deferred);
                    assert!(lease.poll_exchange(cx, Some(&mut deferred)).is_pending());
                    assert!(lease.needs_full_poll);
                    Poll::Ready(())
                }).await;
            } else {
                first_send.send_data(Bytes::from_static(b"first"), false).unwrap();
            }
            {
                let mut data = std::pin::pin!(first_body.data());
                let item = poll_fn(|cx| {
                    assert!(lease.poll(cx).is_pending());
                    data.as_mut().poll(cx)
                }).await.unwrap().unwrap();
                assert_eq!(&item[..], b"first");
            }

            let same_task_peer = Peer { sender: sender.clone().ready().await.unwrap(), driver: Some(driver.clone()) };
            let (mut packet_sender, _) = same_task_peer.into_same_task_request_parts().await;
            assert!(driver.state.lock().unwrap().lease.is_some());
            let packet = packet_sender.send_complete_request(request(), Some(Bytes::from_static(b"packet"))).unwrap();
            let mut packet = std::pin::pin!(packet);
            let mut packet_body = poll_fn(|cx| {
                assert!(lease.poll(cx).is_pending());
                packet.as_mut().poll(cx)
            }).await.unwrap().into_body();
            {
                let mut data = std::pin::pin!(packet_body.data());
                let item = poll_fn(|cx| {
                    assert!(lease.poll(cx).is_pending());
                    data.as_mut().poll(cx)
                }).await.unwrap().unwrap();
                assert_eq!(&item[..], b"packet");
            }
            assert!(packet_body.data().await.is_none());

            let peer = Peer { sender: sender.ready().await.unwrap(), driver: Some(driver.clone()) };
            let (mut sender, returned_driver) = peer.into_request_parts();
            assert!(returned_driver.is_some());
            assert!(driver.state.lock().unwrap().lease.is_none());
            poll_fn(|cx| {
                assert!(lease.poll(cx).is_ready());
                Poll::Ready(())
            }).await;

            let (second_response, mut second_send) = sender.send_request(request(), false).unwrap();
            second_send.send_data(Bytes::from_static(b"second"), true).unwrap();
            let mut second_body = second_response.await.unwrap().into_body();
            assert_eq!(&second_body.data().await.unwrap().unwrap()[..], b"second");
            assert!(second_body.data().await.is_none());

            let live = InlineOrigin(driver.clone()).claim().unwrap();
            drop(lease);
            assert!(driver.state.lock().unwrap().lease.is_some());
            drop(live);
            assert!(driver.state.lock().unwrap().lease.is_none());
            first_send.send_data(Bytes::from_static(b"done"), true).unwrap();
            assert_eq!(&first_body.data().await.unwrap().unwrap()[..], b"done");
            assert!(first_body.data().await.is_none());
            server.abort();
        }).await.unwrap();
    }
}

#[cfg(test)]
std::thread_local! {
    static UPLOAD_HITS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}
#[cfg(test)]
mod upload_arm_tests {
    #[tokio::test(flavor = "current_thread")]
    async fn staged_first_frame_returns_to_armed_receiver() {
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let (a,b) = tokio::io::duplex(8192);
            let (mut client,conn) = h2::client::handshake(a).await.unwrap();
            let client_task = tokio::spawn(conn);
            let request = || http::Request::post("http://origin/transport.js/s").body(()).unwrap();
            let (_client_reply,mut tx) = client.send_request(request(),false).unwrap();
            let mut server = h2::server::handshake(b).await.unwrap();
            let (req,_respond) = server.accept().await.unwrap().unwrap();
            let server_task = tokio::spawn(async move { let _ = server.accept().await; });
            let (a,b) = tokio::io::duplex(8192);
            let (mut peer,conn) = h2::client::handshake(a).await.unwrap();
            let peer_task = tokio::spawn(conn);
            let (_peer_reply,send) = peer.send_request(request(),false).unwrap();
            let mut backend = h2::server::handshake(b).await.unwrap();
            let (req2,_reply) = backend.accept().await.unwrap().unwrap();
            let backend_task = tokio::spawn(async move { let _ = backend.accept().await; });
            let mut rx = req2.into_body();
            UPLOAD_HITS.with(|n| n.set(0));
            let mut flushes = 0;
            let forward = forward_body(Body::Direct(Downstream::new(req.into_body(),None)), send,
                Some(Ok(Frame::data(Bytes::from_static(b"first")))), None,
                UploadPairMode::ResumePending, None, || flushes+=1);
            let exchange = async {
                assert_eq!(&rx.data().await.unwrap().unwrap()[..], b"first");
                tx.send_data(Bytes::from_static(b"second"),false).unwrap();
                assert_eq!(&rx.data().await.unwrap().unwrap()[..], b"second");
                let mut trailers = http::HeaderMap::new();
                trailers.insert("x-check",http::HeaderValue::from_static("done"));
                tx.send_trailers(trailers).unwrap();
                assert!(rx.data().await.is_none());
                assert_eq!(rx.trailers().await.unwrap().unwrap()["x-check"], "done");
            };
            let (result,()) = tokio::join!(forward,exchange);
            result.unwrap();
            assert!(flushes>=2);
            if std::env::var("CADDY_SE_EXPERIMENT_XHTTP_ARM_UPLOAD").as_deref()==Ok("1") {
                UPLOAD_HITS.with(|n| assert_eq!(n.get(),1));
            }
            for task in [server_task,backend_task] {task.abort();}
            client_task.abort();
            peer_task.abort();
        }).await.unwrap();
    }

    use super::*;
    #[tokio::test(flavor = "current_thread")]
    async fn request_read_wakes_for_trailers_after_an_armed_data() {
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let (a,b) = tokio::io::duplex(8192);
            let (mut client,conn) = h2::client::handshake(a).await.unwrap();
            let client_task = tokio::spawn(conn);
            let req = http::Request::post("http://origin/transport.js/s").body(()).unwrap();
            let (_response,mut tx) = client.send_request(req,false).unwrap();
            tx.send_data(Bytes::from_static(b"payload"), false).unwrap();
            let mut server = h2::server::handshake(b).await.unwrap();
            let (req,_respond) = server.accept().await.unwrap().unwrap();
            let server_task = tokio::spawn(async move { let _ = server.accept().await; });
            let mut rx = req.into_body();
            let mut first = true;
            std::future::poll_fn(|cx| {
                let frame = std::task::ready!(rx.poll_data_releasing_and_arming(cx,true));
                if first {
                    let (data,end,armed) = frame.unwrap().unwrap();
                    assert_eq!(&data[..],b"payload");
                    assert!(!end && armed);
                    let mut trailers = http::HeaderMap::new();
                    trailers.insert("x-check",http::HeaderValue::from_static("ok"));
                    tx.send_trailers(trailers).unwrap();
                    first = false;
                    Poll::Pending
                } else {
                    assert!(frame.is_none());
                    Poll::Ready(())
                }
            }).await;
            assert_eq!(rx.trailers().await.unwrap().unwrap()["x-check"], "ok");
            server_task.abort();
            client_task.abort();
        }).await.unwrap();
    }
}

#[tokio::test]
async fn bounded_pair_preserves_bytes_and_credit() {
    tokio::time::timeout(Duration::from_secs(3), async {
        let (left,right) = tokio::io::duplex(2048);
        let server = tokio::spawn(async move {
            let mut srv = h2::server::Builder::new().initial_window_size(1024)
                .handshake::<_,Bytes>(right).await.unwrap();
            let (req,mut respond) = srv.accept().await.unwrap().unwrap();
            let drive = tokio::spawn(async move { while srv.accept().await.is_some() {} });
            let mut body = req.into_body();
            let mut got = Vec::new();
            while let Some(part) = body.data().await {
                let part = part.unwrap();
                got.extend_from_slice(&part);
                body.flow_control().release_capacity(part.len()).unwrap();
            }
            assert_eq!(got, [vec![1u8;16384],vec![2u8;110]].concat());
            respond.send_response(Response::new(()),true).unwrap();
            drive
        });
        let (mut client,conn) = h2::client::handshake(left).await.unwrap();
        let task = tokio::spawn(conn);
        client=client.ready().await.unwrap();
        let req=|| Request::post("http://localhost/a/1").body(()).unwrap();
        assert!(client.send_complete_pair(req(),Bytes::from(vec![1;16385]),Bytes::new()).is_err());
        assert!(client.send_complete_pair(req(),Bytes::new(),Bytes::from(vec![1;16385])).is_err());
        let res=client.send_complete_pair(req(),Bytes::from(vec![1;16384]),Bytes::from(vec![2;110])).unwrap().await.unwrap();
        assert_eq!(res.status(),200);
        server.await.unwrap().abort();
        task.abort();
    }).await.unwrap();
}

#[cfg(test)]
mod inline_meta_tests {
    use super::*;
    use std::alloc::{GlobalAlloc, Layout, System};
    use std::cell::Cell;
    use std::hint::black_box;
    thread_local! { static COUNT: Cell<Option<usize>> = const { Cell::new(None) }; }
    struct TestAllocator;
    #[global_allocator]
    static ALLOC: TestAllocator = TestAllocator;
    // Test binary only. Delegate the unmodified layout and pointer to System.
    unsafe impl GlobalAlloc for TestAllocator {
        unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
            COUNT.with(|c| if let Some(n)=c.get() { c.set(Some(n.saturating_add(1))) });
            unsafe { System.alloc(layout) }
        }
        unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
            unsafe { System.dealloc(ptr,layout) }
        }
    }

    #[test]
    fn inline_meta_routes() {
        for shard in [None,Some(0),Some(1),Some(2),Some(3)] {
            for flags in 0..4 {
                let mut ext=http::Extensions::new();
                if let Some(i)=shard { ext.insert(UpstreamShard(i)); }
                if flags&1!=0 { ext.insert(UseH2ForPacket); }
                if flags&2!=0 { ext.insert(YieldBeforeCoalescedPacket); }
                let mut m=RouteMeta::new(shard.map(UpstreamShard));
                m.prefer_h2=flags&1!=0;
                m.yield_first=flags&2!=0;
                assert_eq!(m,RouteMeta::from_extensions(&ext));
                assert_eq!(m.shard as usize,shard.unwrap_or(0));
            }
        }
    }
    #[test]
    fn inline_meta_cost() {
        let count = |inline:bool| {
            COUNT.with(|c|c.set(Some(0)));
            for n in 0..1024 {
                let shard=UpstreamShard(black_box(n&1));
                if inline {
                    black_box(Some(RouteMeta::new(Some(shard))));
                } else {
                    let mut ext=http::Extensions::new();
                    ext.insert(shard);
                    black_box(ext);
                }
            }
            COUNT.with(|c|c.take().unwrap())
        };
        let old=count(false);
        let new=count(true);
        eprintln!("META_TEST extensions_alloc={} inline_alloc={} body_bytes={} downstream_bytes={} metadata_bytes={}",old,new,std::mem::size_of::<Body>(),std::mem::size_of::<Downstream>(),std::mem::size_of::<Option<RouteMeta>>());
        assert_eq!(new,0);
        assert!(old>=1024);
    }
}

#[cfg(test)]
#[test]
fn h1_pair_eligibility() {
    use http::header::*;
    let a=Bytes::from(vec![1; PACKET_FRAME_LIMIT]);
    let b=Bytes::from(vec![2; 110]);
    let mut req=Request::post("http://test.local/p/s/1")
        .header(CONTENT_LENGTH,"16494").body(()).unwrap();
    assert!(PacketHttp1::accepts_pair(&req,&a,&b));
    assert!(!PacketHttp1::accepts_pair(&req,&a,&a));
    for name in [TE,EXPECT,TRAILER,TRANSFER_ENCODING,CONNECTION,UPGRADE] {
        req.headers_mut().insert(name.clone(),HeaderValue::from_static("test"));
        assert!(!PacketHttp1::accepts_pair(&req,&a,&b));
        req.headers_mut().remove(name);
    }
    req.headers_mut().append(CONTENT_LENGTH,HeaderValue::from_static("16494"));
    assert!(!PacketHttp1::accepts_pair(&req,&a,&b));
    let full=PacketHttp1::join(a,b);
    assert_eq!(full.len(),16494);
    assert!(full[..16384].iter().all(|v| *v==1));
    assert!(full[16384..].iter().all(|v| *v==2));
}

fn pair_stat(index:usize) {
    thread_local! { static COUNTS: std::cell::Cell<[usize;5]> = const { std::cell::Cell::new([0;5]) }; }
    COUNTS.with(|v| {
        let mut a=v.get();
        if index==0 && a[0]!=0 && a[0]%256==0 {
            eprintln!("pair_stats {} {} {} {} {}",a[0],a[1],a[2],a[3],a[4]);
        }
        a[index]+=1;
        v.set(a);
    });
}

// Guard peer settings, byte ordering and flush-on-backpressure on tiny sockets.
// A complete response to the warmup request ensures we received the peer's
// SETTINGS before sending the pair. All stream activity is on synthetic data.
#[cfg(test)]
#[tokio::test(flavor = "current_thread")]
async fn checked_origin_join_respects_the_peer_and_half_close() {
    for cap in [16384_u32, 32768] {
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
                    assert_eq!(got, [vec![17u8; 16384], vec![243u8; 16384]].concat());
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
                upload.send_data(Bytes::from(vec![17u8; 16384]), false).unwrap();
                upload.send_data(Bytes::from(vec![243u8; 16384]), !trailers).unwrap();
                if trailers {
                    let mut h = http::HeaderMap::new();
                    h.insert("x-flow", http::HeaderValue::from_static("complete"));
                    upload.send_trailers(h).unwrap();
                }
                assert_eq!(resp.await.unwrap().status(), 200);
                let (frames, worker) = server.await.unwrap();
                let expect_join = cap == 32768 &&
                    std::env::var("CADDY_SE_EXPERIMENT_H2_ORIGIN_JOIN_32").is_ok_and(|v| v == "1");
                assert_eq!(frames, if expect_join { vec![32768] } else { vec![16384,16384] });
                worker.abort();
                drive.abort();
            }).await.unwrap();
        }
    }
}

// Guard peer settings, byte ordering and flush-on-backpressure on tiny sockets.
// A complete response to the warmup request ensures we received the peer's
// SETTINGS before sending the pair. All stream activity is on synthetic data.
#[cfg(test)]
#[tokio::test(flavor = "current_thread")]
async fn four_ready_frames_respect_window_and_trailers() {
    for cap in [16384_u32, 32768] {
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
                    assert_eq!(got, [vec![17u8; 16384], vec![243u8; 16384]].concat());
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
                for _ in 0..2 {upload.send_data(Bytes::from(vec![17u8; 8192]), false).unwrap();}
                upload.send_data(Bytes::from(vec![243u8; 8192]), false).unwrap();
                upload.send_data(Bytes::from(vec![243u8; 8192]), !trailers).unwrap();
                if trailers {
                    let mut h = http::HeaderMap::new();
                    h.insert("x-flow", http::HeaderValue::from_static("complete"));
                    upload.send_trailers(h).unwrap();
                }
                assert_eq!(resp.await.unwrap().status(), 200);
                let (frames, worker) = server.await.unwrap();
                let expect_join = cap == 32768 &&
                    std::env::var("CADDY_SE_EXPERIMENT_H2_ORIGIN_JOIN_32").is_ok_and(|v| v == "1");
                if std::env::var("CADDY_SE_EXPERIMENT_ORIGIN_RUN").is_ok_and(|v| v=="1") {
                    assert_eq!(frames, if expect_join {vec![32768]} else {vec![16384,16384]});
                }
                worker.abort();
                drive.abort();
            }).await.unwrap();
        }
    }
}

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
                    body.join_origin_updates();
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

// The application releases a complete burst only after the driver has
// parked. An update with ample remaining credit should be picked up by
// the next useful socket turn. A small or depleted window must wake now.
// All second bursts are deliberately larger than both initial windows.
#[cfg(test)]
#[tokio::test(flavor = "current_thread")]
async fn origin_updates_make_progress_without_another_request() {
    for (stream_kib, pool_kib, first_kib, paired, wake) in [
        (256, 512, 128, false, true),
        (256, 512, 128, true, false),
        (256, 512, 240, true, true),
        (512, 256, 240, true, true),
        (64, 128, 48, true, true),
        (512, 1024, 256, true, false),
    ] {
        timeout(Duration::from_secs(8), async {
            let first = first_kib * 1024;
            let (left,right) = tokio::io::duplex(3071);
            let (go,wait) = tokio::sync::oneshot::channel::<()>();
            let server = tokio::spawn(async move {
                let mut srv=h2::server::handshake(right).await.unwrap();
                let (_,mut respond)=srv.accept().await.unwrap().unwrap();
                let mut send=respond.send_response(Response::new(()),false).unwrap();
                tokio::spawn(async move {
                    send.send_data(Bytes::from(vec![61;first]),false).unwrap();
                    wait.await.unwrap();
                    send.send_data(Bytes::from(vec![82;2_101_091]),true).unwrap();
                });
                while srv.accept().await.is_some() {}
            });
            let (client,mut conn)=h2::client::Builder::new()
                .initial_window_size(stream_kib*1024)
                .initial_connection_window_size(pool_kib*1024)
                .handshake::<_, Bytes>(left).await.unwrap();
            let turns=Arc::new(AtomicUsize::new(0));
            let counted=turns.clone();
            let drive=tokio::spawn(poll_fn(move |cx| {
                counted.fetch_add(1,Ordering::Relaxed);
                Pin::new(&mut conn).poll(cx)
            }));
            let mut client=client.ready().await.unwrap();
            let req=Request::get("http://origin/receive").body(()).unwrap();
            let (head,_out)=client.send_request(req,true).unwrap();
            let mut body=head.await.unwrap().into_body();
            body.batch_window_updates_balanced();
            if paired { body.join_origin_updates(); }
            let mut got=0;
            while got<first {
                let bytes=body.data().await.unwrap().unwrap();
                assert!(bytes.iter().all(|b|*b==61));
                got+=bytes.len();
            }
            assert_eq!(got,first);
            for _ in 0..8 { tokio::task::yield_now().await; }
            let prior=turns.load(Ordering::Relaxed);
            assert_eq!(body.flow_control().used_capacity(),first);
            body.flow_control().release_capacity(first).unwrap();
            for _ in 0..8 { tokio::task::yield_now().await; }
            assert_eq!(turns.load(Ordering::Relaxed)!=prior,wake,"{stream_kib}/{pool_kib}/{first_kib} join={paired}");
            go.send(()).unwrap();
            let mut second=0;
            while let Some(data)=body.data().await {
                let bytes=data.unwrap();
                assert!(bytes.iter().all(|b|*b==82));
                second+=bytes.len();
                body.flow_control().release_capacity(bytes.len()).unwrap();
            }
            assert_eq!(second,2_101_091);
            assert_eq!(body.flow_control().used_capacity(),0);
            drive.abort();
            server.abort();
        }).await.unwrap();
    }
}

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
async fn local_grpc_full_frame_tail_and_trailers() {
    for &suffix in &[1usize, 10, 128, 257] {
     for cap in [16384_u32, 32768] {
        for trailers in [false, true] {
            timeout(Duration::from_secs(5), async {
                let (left, right) = tokio::io::duplex(37);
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
                    assert_eq!(got, [vec![17u8; 16384], vec![243u8; suffix]].concat());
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
                    .contiguous_default_data(grpc_prefix(true, false, Some("2"))).pack_ready_origin()
                    .handshake(left).await.unwrap();
                let drive = tokio::spawn(conn);
                let new_req = || Request::post("http://origin/body").body(()).unwrap();
                client = client.ready().await.unwrap();
                assert_eq!(client.send_request(new_req(), true).unwrap().0.await.unwrap().status(), 200);
                client = client.ready().await.unwrap();
                let (resp, mut upload) = client.send_request(new_req(), false).unwrap();
                let msg = [vec![17u8; 16384], vec![243u8; suffix]].concat();
                upload.send_data(Bytes::from(msg), !trailers).unwrap();
                if trailers {
                    let mut h = http::HeaderMap::new();
                    h.insert("x-flow", http::HeaderValue::from_static("complete"));
                    upload.send_trailers(h).unwrap();
                }
                assert_eq!(resp.await.unwrap().status(), 200);
                let (frames, worker) = server.await.unwrap();
                assert_eq!(frames, if cap == 32768 { vec![16384 + suffix] } else { vec![16384, suffix] });
                worker.abort();
                drive.abort();
            }).await.unwrap();
        }
    }
}
}
