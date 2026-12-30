//! Explicit local origin. Addresses come from configuration only.
//! HTTP authority, forwarded identity, and TLS policy are independent of this socket.
use std::{
    error::Error, fmt, io, net::SocketAddrV4, path::Path, pin::Pin, sync::Arc,
    task::{Context, Poll}, time::Duration,
};
use hyper_util::client::legacy::connect::{Connected, Connection};
use tokio::{
    io::{AsyncRead, AsyncWrite, ReadBuf},
    net::{TcpStream, UnixStream},
};

#[derive(Clone, Debug)]
pub(crate) enum OriginAddr {
    Tcp(SocketAddrV4),
    Unix(Arc<Path>),
}

impl From<SocketAddrV4> for OriginAddr {
    fn from(a: SocketAddrV4) -> Self {
        Self::Tcp(a)
    }
}

impl OriginAddr {
    pub(crate) fn parse(value: &str) -> Result<Self, Box<dyn Error>> {
        let Some(p) = value.strip_prefix("unix/") else {
            return Ok(Self::Tcp(super::loopback_socket(value)?));
        };
        // Require an absolute Linux filesystem path. Reject abstract addresses,
        // placeholders and path traversal. A socket may appear after provision.
        if !p.starts_with('/') || p.len() > 107
            || p.chars().any(|c| c.is_control() || matches!(c, '{' | '}' | '|' | '\\'))
            || p[1..].split('/').any(|s| matches!(s, "" | "." | "..")) {
            return Err("expected unix//absolute/path to a local socket".into());
        }
        Ok(Self::Unix(Arc::from(Path::new(p))))
    }
}

// For a request with no Host, never use a filesystem path as :authority.
impl fmt::Display for OriginAddr {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Tcp(addr) => fmt::Display::fmt(addr, f),
            Self::Unix(_) => f.write_str("localhost"),
        }
    }
}

pub(crate) enum OriginIo {
    Tcp(TcpStream),
    Unix(UnixStream),
}

impl OriginIo {
    #[inline]
    pub(crate) fn poll_read_ready(&self, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        match self {
            Self::Tcp(t) => t.poll_read_ready(cx),
            Self::Unix(u) => u.poll_read_ready(cx),
        }
    }

    pub(crate) async fn dial(address: OriginAddr) -> io::Result<Self> {
        tokio::time::timeout(Duration::from_secs(3), async move {
            match address {
                OriginAddr::Tcp(addr) => {
                    let stream = TcpStream::connect(addr).await?;
                    stream.set_nodelay(true)?;
                    Ok(Self::Tcp(stream))
                }
                OriginAddr::Unix(p) => UnixStream::connect(p.as_ref()).await.map(Self::Unix),
            }
        }).await.map_err(|_| io::Error::new(io::ErrorKind::TimedOut, "upstream connection timed out"))?
    }
}

impl Connection for OriginIo {
    fn connected(&self) -> Connected {
        match self {
            Self::Tcp(t) => Connection::connected(t),
            Self::Unix(_) => Connected::new(),
        }
    }
}

macro_rules! delegate {
    ($me:expr, $method:ident $(, $arg:expr)*) => {
        match $me.get_mut() {
            Self::Tcp(t) => Pin::new(t).$method($($arg),*),
            Self::Unix(u) => Pin::new(u).$method($($arg),*),
        }
    };
}

impl AsyncRead for OriginIo {
    #[inline]
    fn poll_read(self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
        delegate!(self, poll_read, cx, buf)
    }
}

impl AsyncWrite for OriginIo {
    #[inline]
    fn poll_write(self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &[u8]) -> Poll<io::Result<usize>> {
        delegate!(self, poll_write, cx, buf)
    }
    #[inline]
    fn is_write_vectored(&self) -> bool {
        match self {
            Self::Tcp(t) => t.is_write_vectored(),
            Self::Unix(u) => u.is_write_vectored(),
        }
    }
    #[inline]
    fn poll_write_vectored(self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &[io::IoSlice<'_>]) -> Poll<io::Result<usize>> {
        delegate!(self, poll_write_vectored, cx, buf)
    }
    #[inline]
    fn poll_flush(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        delegate!(self, poll_flush, cx)
    }
    #[inline]
    fn poll_shutdown(self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        delegate!(self, poll_shutdown, cx)
    }
}

