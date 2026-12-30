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
    Ok(TlsAcceptor::from(Arc::new(build_server_config(chain,key)?)))
}
pub(crate) fn build_server_config(chain:&str,key:&str) -> Result<ServerConfig,Box<dyn std::error::Error>> {
    let certificates=CertificateDer::pem_file_iter(chain)?.collect::<Result<Vec<_>,_>>()?;
    let key=PrivateKeyDer::from_pem_file(key)?;
    // Preserve the established per-host TLS 1.3 cipher preference.
    // Keep every default suite and the standard TLS versions available.
    let mut provider = tokio_rustls::rustls::crypto::aws_lc_rs::default_provider();
    // Require support in this build while letting rustls negotiate normally.
    // Peers offering only the standard classical groups must still work.
    if !provider.kx_groups.iter().any(|g| g.name() == rustls::NamedGroup::X25519MLKEM768) {
        return Err("rustls provider is missing the configured hybrid group".into());
    }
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
    Ok(cfg)
}

pub struct Prefix {
    pub socket:TcpStream,
    pub ahead:bytes::Bytes,
    pub gather:bool,
    pub can_park:bool,
    pub pending_socket:bool,
}
impl AsyncRead for Prefix {
    fn poll_read(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&mut ReadBuf<'_>)->Poll<io::Result<()>>{
        self.pending_socket=false;
        if !self.ahead.is_empty() {
            let count=buf.remaining().min(self.ahead.len());
            buf.put_slice(&self.ahead.split_to(count));
            return Poll::Ready(Ok(()));
        }
        let result=Pin::new(&mut self.socket).poll_read(cx,buf);
        self.pending_socket=result.is_pending();
        result
    }
}
impl AsyncWrite for Prefix {
    fn poll_write(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&[u8])->Poll<io::Result<usize>>{
        Pin::new(&mut self.socket).poll_write(cx,buf)
    }
    fn is_write_vectored(&self)->bool {
        self.gather && self.socket.is_write_vectored()
    }
    fn poll_write_vectored(mut self:Pin<&mut Self>,cx:&mut Context<'_>,parts:&[IoSlice<'_>])->Poll<io::Result<usize>> {
        if self.gather && parts.len()>1 {
            return Pin::new(&mut self.socket).poll_write_vectored(cx,parts);
        }
        let first = parts.iter().find(|p|!p.is_empty()).map_or(&[][..],|p|&p[..]);
        Pin::new(&mut self.socket).poll_write(cx,first)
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
            // Only the last read can establish this hint. The completion
            // of any plaintext read invalidates it, including short reads.
            Self::Secure(s) if s.get_ref().0.can_park && s.get_ref().0.pending_socket
                && s.get_ref().0.ahead.is_empty() => s.get_ref().0.socket.poll_read_ready(cx),
            Self::Secure(_)=>Poll::Ready(Ok(())),
        }
    }
}
impl AsyncRead for Wire {
    fn poll_read(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&mut ReadBuf<'_>)->Poll<io::Result<()>>{
        match &mut *self {
            Self::Raw(t)=>Pin::new(t).poll_read(cx,buf),
            Self::Secure(t)=>{
                t.get_mut().0.pending_socket=false;
                let result=Pin::new(t.as_mut()).poll_read(cx,buf);
                if result.is_ready() {t.get_mut().0.pending_socket=false;}
                result
            }
        }
    }
}
impl AsyncWrite for Wire {
    fn poll_write(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&[u8])->Poll<io::Result<usize>>{
        match &mut *self {
            Self::Raw(t)=>Pin::new(t).poll_write(cx,buf),
            Self::Secure(t)=>Pin::new(t.as_mut()).poll_write(cx,buf),
        }
    }
    fn poll_write_vectored(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&[IoSlice<'_>])->Poll<io::Result<usize>>{
        match &mut *self {
            Self::Raw(t)=>Pin::new(t).poll_write_vectored(cx,buf),
            Self::Secure(t)=>Pin::new(t.as_mut()).poll_write_vectored(cx,buf),
        }
    }
    fn is_write_vectored(&self)->bool{
        match self { Self::Raw(t)=>t.is_write_vectored(), Self::Secure(t)=>t.is_write_vectored() }
    }
    fn poll_flush(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        match &mut *self {
            Self::Raw(t)=>Pin::new(t).poll_flush(cx),
            Self::Secure(t)=>Pin::new(t.as_mut()).poll_flush(cx),
        }
    }
    fn poll_shutdown(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        match &mut *self {
            Self::Raw(t)=>Pin::new(t).poll_shutdown(cx),
            Self::Secure(t)=>Pin::new(t.as_mut()).poll_shutdown(cx),
        }
    }
}

#[cfg(test)]
#[tokio::test(flavor="current_thread")]
async fn prefix_ciphertext_progress() {
    use tokio::io::{AsyncReadExt,AsyncWriteExt};
    use tokio::time::{timeout,Duration};
    timeout(Duration::from_secs(8),async{
        for gather in [false,true] {
            let l=tokio::net::TcpListener::bind(std::net::SocketAddr::from(([127,0,0,1],0))).await.unwrap();
            let socket=TcpStream::connect(l.local_addr().unwrap()).await.unwrap();
            let (mut reader,_)=l.accept().await.unwrap();
            let mut s=Prefix{socket,ahead:bytes::Bytes::new(),gather,can_park:false,pending_socket:false};
            let receive=tokio::spawn(async move {
                tokio::time::sleep(Duration::from_millis(8)).await;
                let mut got=Vec::new();
                reader.read_to_end(&mut got).await.unwrap();
                got
            });
            let expected:Vec<_>=(0..4_910_167usize).map(|k|((k*131+3)%251)as u8).collect();
            let mut parts:Vec<IoSlice<'_>>=expected.chunks(16333).flat_map(|x|[IoSlice::new(&[]),IoSlice::new(x)]).collect();
            let mut tail=&mut parts[..];
            while !tail.is_empty() {
                let sent=s.write_vectored(tail).await.unwrap();
                assert!(sent>0);
                IoSlice::advance_slices(&mut tail,sent);
            }
            s.shutdown().await.unwrap();
            assert_eq!(receive.await.unwrap(),expected);
        }
    }).await.unwrap()
}

#[cfg(test)]
#[tokio::test(flavor="current_thread")]
async fn prefix_pending_starts_after_preface_and_clears_on_progress() {
    use tokio::io::{AsyncReadExt,AsyncWriteExt};
    use tokio::time::{timeout,Duration};
    timeout(Duration::from_secs(3),async{
        let l=tokio::net::TcpListener::bind(std::net::SocketAddr::from(([127,0,0,1],0))).await.unwrap();
        let socket=TcpStream::connect(l.local_addr().unwrap()).await.unwrap();
        let (mut client,_)=l.accept().await.unwrap();
        let mut s=Prefix{socket,ahead:bytes::Bytes::from_static(&[6,7]),gather:false,can_park:true,pending_socket:false};
        assert_eq!(s.read_u8().await.unwrap(),6);
        assert!(!s.pending_socket);
        assert_eq!(s.read_u8().await.unwrap(),7);
        std::future::poll_fn(|cx|{
            let mut dst=[0_u8;7];
            let mut buf=ReadBuf::new(&mut dst);
            assert!(Pin::new(&mut s).poll_read(cx,&mut buf).is_pending());
            assert!(s.pending_socket);
            Poll::Ready(())
        }).await;
        client.write_all(&[8]).await.unwrap();
        assert_eq!(s.read_u8().await.unwrap(),8);
        assert!(!s.pending_socket);
        client.shutdown().await.unwrap();
        assert_eq!(s.read(&mut [0_u8;1]).await.unwrap(),0);
        assert!(!s.pending_socket);
    }).await.unwrap()
}
