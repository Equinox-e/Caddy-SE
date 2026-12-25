// A dedicated HTTP/2 listener with an explicitly configured certificate.
// The default Caddy TLS handler remains available for managed certificates.
use std::io::{self,IoSlice};
use std::pin::Pin;
use std::task::{Context,Poll};
use std::sync::Arc;
use tokio::io::{AsyncRead,AsyncWrite,ReadBuf};
use tokio::net::TcpStream;
use tokio_rustls::{TlsAcceptor, rustls::{ServerConfig,pki_types::{pem::PemObject,CertificateDer,PrivateKeyDer}}};

pub fn acceptor(chain:&str,key:&str) -> Result<TlsAcceptor,Box<dyn std::error::Error>> {
    let certificates=CertificateDer::pem_file_iter(chain)?.collect::<Result<Vec<_>,_>>()?;
    let key=PrivateKeyDer::from_pem_file(key)?;
    // ring needs both AES and carry-less multiply for fast AES-GCM.
    // Keep every default suite and the standard TLS versions available.
    let mut provider = tokio_rustls::rustls::crypto::ring::default_provider();
    #[cfg(target_arch = "x86_64")]
    let prefer_chacha = !(std::is_x86_feature_detected!("aes")
        && std::is_x86_feature_detected!("pclmulqdq"));
    #[cfg(not(target_arch = "x86_64"))]
    let prefer_chacha = false;
    if prefer_chacha {
        use tokio_rustls::rustls::CipherSuite::*;
        provider.cipher_suites.sort_by_key(|s| !matches!(s.suite(),
            TLS13_CHACHA20_POLY1305_SHA256
            | TLS_ECDHE_RSA_WITH_CHACHA20_POLY1305_SHA256
            | TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305_SHA256));
    }
    let mut cfg = ServerConfig::builder_with_provider(Arc::new(provider))
        .with_safe_default_protocol_versions()?
        .with_no_client_auth()
        .with_single_cert(certificates,key)?;
    cfg.ignore_client_order = prefer_chacha;
    cfg.alpn_protocols=vec![b"h2".to_vec()];
    Ok(TlsAcceptor::from(Arc::new(cfg)))
}

pub struct Prefix {
    pub socket:TcpStream,
    pub ahead:bytes::Bytes,
}
impl AsyncRead for Prefix {
    fn poll_read(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&mut ReadBuf<'_>)->Poll<io::Result<()>>{
        if !self.ahead.is_empty() {
            let count=buf.remaining().min(self.ahead.len());
            buf.put_slice(&self.ahead.split_to(count));
            return Poll::Ready(Ok(()));
        }
        Pin::new(&mut self.socket).poll_read(cx,buf)
    }
}
impl AsyncWrite for Prefix {
    fn poll_write(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&[u8])->Poll<io::Result<usize>>{
        Pin::new(&mut self.socket).poll_write(cx,buf)
    }
    fn poll_flush(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        Pin::new(&mut self.socket).poll_flush(cx)
    }
    fn poll_shutdown(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        Pin::new(&mut self.socket).poll_shutdown(cx)
    }
}
pub enum Wire { Raw(TcpStream), Secure(Box<tokio_rustls::server::TlsStream<Prefix>>) }
impl Wire {
    pub fn poll_read_ready(&self,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        match self {
            Self::Raw(s)=>s.poll_read_ready(cx),
            // TLS may have plaintext available even when epoll is idle.
            Self::Secure(_)=>Poll::Ready(Ok(())),
        }
    }
    fn stream(&mut self)->Pin<&mut dyn Duplex>{
        match self { Self::Raw(t)=>Pin::new(t),Self::Secure(t)=>Pin::new(t.as_mut()) }
    }
}
trait Duplex:AsyncRead+AsyncWrite+Unpin {}
impl<T:AsyncRead+AsyncWrite+Unpin> Duplex for T {}
impl AsyncRead for Wire {
    fn poll_read(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&mut ReadBuf<'_>)->Poll<io::Result<()>>{
        self.stream().poll_read(cx,buf)
    }
}
impl AsyncWrite for Wire {
    fn poll_write(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&[u8])->Poll<io::Result<usize>>{
        self.stream().poll_write(cx,buf)
    }
    fn poll_write_vectored(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&[IoSlice<'_>])->Poll<io::Result<usize>>{
        self.stream().poll_write_vectored(cx,buf)
    }
    fn is_write_vectored(&self)->bool{
        match self { Self::Raw(t)=>t.is_write_vectored(), Self::Secure(t)=>t.is_write_vectored() }
    }
    fn poll_flush(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        self.stream().poll_flush(cx)
    }
    fn poll_shutdown(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        self.stream().poll_shutdown(cx)
    }
}
