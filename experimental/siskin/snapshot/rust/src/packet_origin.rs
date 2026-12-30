use crate::{BoxError, Endpoint};
use bytes::Bytes;
use http_body::Body as _;
use http_body_util::Full;
use hyper::body::Incoming;
use hyper::client::conn::http1::{self, Connection, SendRequest};
use hyper::{Request, Response};
use hyper_util::rt::TokioIo;
use std::collections::VecDeque;
use std::future::{Future, poll_fn};
use std::io;
#[cfg(test)]
use std::net::SocketAddrV4;
use std::pin::Pin;
use std::sync::{Arc, Mutex, Weak};
use std::task::Poll;
use crate::origin_io::{OriginAddr, OriginIo};
use tokio::sync::Notify;
use tokio::task::JoinHandle;
use tokio::time::{Duration, Instant, sleep_until};

const IDLE_TIMEOUT: Duration = Duration::from_secs(120);
const MAX_IDLE: usize = 8;
type PacketBody = Full<Bytes>;

pub(crate) struct InlinePacketPool {
    address: OriginAddr,
    idle: Mutex<VecDeque<IdlePacketConnection>>,
    available: Arc<Notify>,
    reaper: JoinHandle<()>,
}

struct IdlePacketConnection {
    expires: Instant,
    connection: PacketConnection,
}

struct PacketConnection {
    sender: SendRequest<PacketBody>,
    driver: Connection<TokioIo<OriginIo>, PacketBody>,
}

impl InlinePacketPool {
    pub(crate) fn new(address: impl Into<OriginAddr>) -> Arc<Self> {
        let address = address.into();
        Arc::new_cyclic(|pool: &Weak<Self>| {
            let available = Arc::new(Notify::new());
            Self {
                address,
                idle: Mutex::new(VecDeque::new()),
                reaper: tokio::spawn(Self::reap(pool.clone(), Arc::clone(&available))),
                available,
            }
        })
    }

    fn expire(idle: &mut VecDeque<IdlePacketConnection>) {
        let now = Instant::now();
        while idle.front().is_some_and(|entry| entry.expires <= now) {
            idle.pop_front();
        }
    }

    async fn reap(pool: Weak<Self>, available: Arc<Notify>) {
        loop {
            let deadline = {
                let Some(pool) = pool.upgrade() else { return; };
                let mut idle = pool.idle.lock().unwrap();
                Self::expire(&mut idle);
                idle.front().map(|entry| entry.expires)
            };
            if let Some(deadline) = deadline {
                sleep_until(deadline).await;
            } else {
                available.notified().await;
            }
        }
    }

    fn take_idle(&self) -> Option<PacketConnection> {
        let mut idle = self.idle.lock().unwrap();
        Self::expire(&mut idle);
        idle.pop_back().map(|entry| entry.connection)
    }

    fn recycle(&self, connection: PacketConnection) {
        let mut idle = self.idle.lock().unwrap();
        Self::expire(&mut idle);
        if idle.len() == MAX_IDLE {
            return;
        }
        let was_empty = idle.is_empty();
        idle.push_back(IdlePacketConnection { expires: Instant::now() + IDLE_TIMEOUT, connection });
        if was_empty {
            self.available.notify_one();
        }
    }

    async fn checkout(&self) -> Result<PacketConnection, BoxError> {
        // A stale idle socket can be discarded before sending any request.
        while let Some(mut connection) = self.take_idle() {
            if connection.ready().await.is_ok() {
                return Ok(connection);
            }
        }
        let socket = Endpoint::connect(self.address.clone()).await?;
        let (sender, driver) = http1::handshake(TokioIo::new(socket)).await?;
        let mut connection = PacketConnection { sender, driver };
        connection.ready().await?;
        Ok(connection)
    }

    pub(crate) async fn request(
        self: &Arc<Self>,
        request: Request<PacketBody>,
    ) -> Result<Response<Incoming>, BoxError> {
        let mut connection = self.checkout().await?;
        let (response, open) = connection.send(request).await?;
        if open {
            if response.body().is_end_stream() && connection.sender.is_ready() {
                self.recycle(connection);
            } else {
                let pool = Arc::clone(self);
                // Keep driving streamed bodies even if the frontend is waiting
                // for flow-control credit. Return to the pool only when ready.
                tokio::spawn(async move {
                    if connection.ready().await.is_ok() {
                        pool.recycle(connection);
                    }
                });
            }
        }
        Ok(response)
    }
}

impl Drop for InlinePacketPool {
    fn drop(&mut self) {
        self.reaper.abort();
    }
}

impl PacketConnection {
    async fn ready(&mut self) -> Result<(), BoxError> {
        poll_fn(|cx| {
            if let Poll::Ready(result) = Pin::new(&mut self.driver).poll(cx) {
                return Poll::Ready(result.map_err(BoxError::from).and_then(|()| Err(closed())));
            }
            self.sender.poll_ready(cx).map(|result| result.map_err(Into::into))
        }).await
    }

    async fn send(&mut self, request: Request<PacketBody>) -> Result<(Response<Incoming>, bool), BoxError> {
        // After dispatch a failure is reported without replaying the POST.
        let mut response = std::pin::pin!(self.sender.send_request(request));
        poll_fn(|cx| {
            let drive = Pin::new(&mut self.driver).poll(cx);
            match response.as_mut().poll(cx) {
                Poll::Ready(result) => Poll::Ready(result.map(|head| (head, drive.is_pending())).map_err(Into::into)),
                Poll::Pending => match drive {
                    Poll::Ready(result) => Poll::Ready(result.map_err(BoxError::from).and_then(|()| Err(closed()))),
                    Poll::Pending => Poll::Pending,
                },
            }
        }).await
    }
}

fn closed() -> BoxError {
    io::Error::new(io::ErrorKind::UnexpectedEof, "HTTP/1 origin closed").into()
}

#[cfg(test)]
mod tests {
    use super::*;
    use http_body_util::BodyExt;
    use hyper::server::conn::http1::Builder;
    use hyper::service::service_fn;
    use std::convert::Infallible;
    use std::net::SocketAddr;
    use tokio::net::TcpListener;
    use tokio::time::timeout;

    async fn listener() -> (TcpListener, SocketAddrV4) {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let SocketAddr::V4(address) = listener.local_addr().unwrap() else { unreachable!(); };
        (listener, address)
    }

    fn request(path: &str, data: &'static [u8]) -> Request<PacketBody> {
        Request::post(path)
            .header(http::header::HOST, "client.example:443")
            .body(Full::new(Bytes::from_static(data))).unwrap()
    }

    #[tokio::test]
    async fn empty_response_reuses_the_connection_and_streamed_body_is_forwarded() {
        timeout(Duration::from_secs(3), async {
            let (listener, address) = listener().await;
            let serve = tokio::spawn(async move {
                // Both requests must reach the same accepted TCP socket.
                let (socket, _) = listener.accept().await.unwrap();
                let service = service_fn(|request: Request<Incoming>| async move {
                    assert_eq!(request.headers()[http::header::HOST], "client.example:443");
                    let (parts, body) = request.into_parts();
                    let data = body.collect().await.unwrap().to_bytes();
                    let response = match parts.uri.path_and_query().unwrap().as_str() {
                        "/transport.js/session/1?q=a%2Fb" => {
                            assert_eq!(&data[..], b"first");
                            Bytes::new()
                        }
                        "/transport.js/session/2" => {
                            assert_eq!(&data[..], b"second");
                            Bytes::from_static(b"streamed response")
                        }
                        _ => panic!("unexpected origin request target"),
                    };
                    Ok::<_, Infallible>(Response::new(Full::new(response)))
                });
                Builder::new().serve_connection(TokioIo::new(socket), service).await.unwrap();
            });
            let pool = InlinePacketPool::new(address);
            let first = pool.request(request("/transport.js/session/1?q=a%2Fb", b"first")).await.unwrap();
            assert!(first.body().is_end_stream());
            assert_eq!(pool.idle.lock().unwrap().len(), 1);
            let second = pool.request(request("/transport.js/session/2", b"second")).await.unwrap();
            assert_eq!(&second.into_body().collect().await.unwrap().to_bytes()[..], b"streamed response");
            drop(pool);
            serve.abort();
        }).await.unwrap();
    }

    #[tokio::test]
    async fn closed_origin_does_not_replay_the_post() {
        timeout(Duration::from_secs(3), async {
            let (listener, address) = listener().await;
            let serve = tokio::spawn(async move {
                let (socket, _) = listener.accept().await.unwrap();
                let received = Arc::new(Notify::new());
                {
                    let observed = Arc::clone(&received);
                    let service = service_fn(move |request: Request<Incoming>| {
                        let observed = Arc::clone(&observed);
                        async move {
                            let data = request.into_body().collect().await.unwrap().to_bytes();
                            assert_eq!(&data[..], b"once");
                            observed.notify_one();
                            std::future::pending::<Result<Response<PacketBody>, Infallible>>().await
                        }
                    });
                    tokio::select! {
                        _ = Builder::new().serve_connection(TokioIo::new(socket), service) => {
                            panic!("origin was closed before reading the body");
                        }
                        _ = received.notified() => {}
                    }
                }
                assert!(timeout(Duration::from_millis(100), listener.accept()).await.is_err());
            });
            let pool = InlinePacketPool::new(address);
            assert!(pool.request(request("/transport.js/session/1", b"once")).await.is_err());
            serve.await.unwrap();
        }).await.unwrap();
    }
}
