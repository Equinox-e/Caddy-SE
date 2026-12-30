// Linux Unix stream adapter. Go retains ownership of the socket, deadlines
// and waiters. All pointers to caller buffers are borrowed for one call.
// Each session is serialized by the caller, including Close.
use std::ffi::{CStr, c_char};
use std::io::{self, Read, Write};
use std::sync::Arc;
use rustls::{ServerConfig, ServerConnection};

const DONE:i32 = 0;
const READ:i32 = 1;
const WRITE:i32 = 2;
const CLOSED:i32 = 3;
const FAIL:i32 = 4;
pub struct Config(Arc<ServerConfig>);
pub struct Session(ServerConnection);

#[repr(C)]
pub struct Hello {
    version: u16,
    cipher: u16,
    sni: [u8; 256],
    alpn: [u8; 16],
}

// SAFETY: Go owns the Unix listener and supplies valid NUL-terminated
// absolute file names. No credential material leaves the TLS library.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_site_new(chain:*const c_char,key:*const c_char)-> *mut Config {
    std::panic::catch_unwind(||{
        if chain.is_null() || key.is_null(){return None}
        let cert=unsafe { CStr::from_ptr(chain) }.to_str().ok()?;
        let key=unsafe { CStr::from_ptr(key) }.to_str().ok()?;
        let mut cfg=crate::se_tls::build_server_config(cert,key).ok()?;
        cfg.alpn_protocols=vec![b"h2".to_vec(),b"http/1.1".to_vec()];
        // Match the dedicated private origin policy. Public TLS, client
        // authentication configurations and TCP listeners never use it.
        cfg.send_tls13_tickets=0;
        cfg.max_tls13_tickets=0;
        cfg.session_storage=Arc::new(rustls::server::NoServerSessionStorage{});
        Some(Box::into_raw(Box::new(Config(Arc::new(cfg)))))
    }).ok().flatten().unwrap_or(std::ptr::null_mut())
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_site_drop(ctx:*mut Config) {
    if !ctx.is_null(){drop(unsafe {Box::from_raw(ctx)})}
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_site_open(ctx:*const Config)-> *mut Session {
    if ctx.is_null(){return std::ptr::null_mut()}
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(||{
        let cfg=unsafe{&*ctx}.0.clone();
        let mut tls=ServerConnection::new(cfg).ok()?;
        tls.set_buffer_limit(Some(65536));
        Some(Box::into_raw(Box::new(Session(tls))))
    })).ok().flatten().unwrap_or(std::ptr::null_mut())
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_site_free(tls:*mut Session) {
    if !tls.is_null(){drop(unsafe{Box::from_raw(tls)})}
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_site_hello(tls:*const Session,out:*mut Hello)->i32 {
    if tls.is_null() || out.is_null(){return 0}
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(||{
        let s=unsafe{&(*tls).0};
        if s.is_handshaking(){return 0}
        let Some(ver)=s.protocol_version() else{return 0};
        let Some(suite)=s.negotiated_cipher_suite() else{return 0};
        let name=s.server_name().unwrap_or("").as_bytes();
        let alpn=s.alpn_protocol().unwrap_or_default();
        let mut h=Hello{version:u16::from(ver),cipher:u16::from(suite.suite()),sni:[0;256],alpn:[0;16]};
        if name.len()>=h.sni.len() || alpn.len()>=h.alpn.len(){return 0}
        h.sni[..name.len()].copy_from_slice(name);
        h.alpn[..alpn.len()].copy_from_slice(alpn);
        unsafe{out.write(h)};
        1
    })).unwrap_or(0)
}

// Never create an owning File from the borrowed fd. A Go RawConn method
// pins it only during this call. No write can generate SIGPIPE.
struct Transport(i32);
fn retry(mut f:impl FnMut()->isize)->io::Result<usize>{
    loop{
        let n=f();
        if n>=0{return Ok(n as usize)}
        let e=io::Error::last_os_error();
        if e.kind()!=io::ErrorKind::Interrupted{return Err(e)}
    }
}
impl Read for Transport{
    fn read(&mut self,buf:&mut [u8])->io::Result<usize>{
        retry(||unsafe{libc::recv(self.0,buf.as_mut_ptr().cast(),buf.len(),libc::MSG_DONTWAIT)})
    }
}
impl Write for Transport{
    fn write(&mut self,buf:&[u8])->io::Result<usize>{
        retry(||unsafe{libc::send(self.0,buf.as_ptr().cast(),buf.len(),libc::MSG_DONTWAIT|libc::MSG_NOSIGNAL)})
    }
    // Only records already encrypted and queued by the TLS library are
    // gathered. No extra reads, delay, or reordering. A short write is
    // returned verbatim so the TLS library advances its own byte cursor.
    fn write_vectored(&mut self, parts:&[io::IoSlice<'_>])->io::Result<usize>{
        if let [only]=parts{return self.write(only)}
        let mut vecs=[libc::iovec{iov_base:std::ptr::null_mut(),iov_len:0};16];
        let mut n=0;
        for data in parts.iter().filter(|s|!s.is_empty()).take(vecs.len()){
            vecs[n]=libc::iovec{iov_base:data.as_ptr().cast_mut().cast(),iov_len:data.len()};
            n+=1;
        }
        if n==0{return Ok(0)}
        // SAFETY: null name/control with zero sizes is valid for sendmsg
        // on a connected Unix stream. Both the array and the immutable
        // plaintext-free buffers outlive this nonblocking call.
        let mut head:libc::msghdr=unsafe{std::mem::zeroed()};
        head.msg_iov=vecs.as_mut_ptr();
        head.msg_iovlen=n as _;
        retry(||unsafe{libc::sendmsg(self.0,&head,libc::MSG_DONTWAIT|libc::MSG_NOSIGNAL)})
    }
    fn flush(&mut self)->io::Result<()>{Ok(())}
}

// Preserve the exact plaintext progress of a write on the Go side. A
// writable notification resumes flushing the encrypted suffix, never a
// second invocation of Writer::write on the original plaintext.
fn drain(t:&mut ServerConnection,fd:&mut Transport)->i32{
    while t.wants_write(){
        match t.write_tls(fd){
            Ok(0)=>return FAIL,
            Ok(_)=>{},
            Err(e) if e.kind()==io::ErrorKind::WouldBlock=>return WRITE,
            Err(_)=>return FAIL,
        }
    }
    DONE
}
fn fill(t:&mut ServerConnection,fd:&mut Transport)->i32{
    match t.read_tls(fd){
        // During the handshake an EOF is terminal and can never authorize a request.
        // After the handshake only an authenticated close_notify is clean.
        Ok(0) if t.is_handshaking()=>CLOSED,
        Ok(0)=>FAIL,
        Ok(_)=>{
            if t.process_new_packets().is_err(){
                // Best effort to emit the TLS alert. No further I/O on errors.
                let _ = drain(t,fd);
                return FAIL
            }
            DONE
        }
        Err(e) if e.kind()==io::ErrorKind::WouldBlock=>READ,
        Err(_)=>FAIL,
    }
}
fn progress(t:&mut ServerConnection,fd:&mut Transport,op:i32,bytes:&mut[u8],done:&mut usize)->i32{
    loop{
        match op{
            0=>{
                let status=drain(t,fd);
                if status!=DONE{return status}
                if !t.is_handshaking(){return DONE}
                let status=fill(t,fd);
                if status!=DONE{return status}
            }
            1=>{
                match t.reader().read(bytes){
                    Ok(0)=>return CLOSED,
                    Ok(n)=>{*done=n;return DONE},
                    Err(e) if e.kind()==io::ErrorKind::WouldBlock=>{},
                    Err(_)=>return FAIL,
                }
                // A concurrent writer may already have filled the send
                // queue. Reads must still make progress on this full-duplex
                // connection. Key-update replies precede further app writes.
                if t.wants_write() && drain(t,fd)==FAIL{return FAIL}
                let status=fill(t,fd);
                if status!=DONE{return status}
            }
            _=>return FAIL,
        }
    }
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_site_step(s:*mut Session,socket:i32,op:i32,buf:*mut u8,len:usize,n:*mut usize)->i32{
    if s.is_null() || socket<0 || n.is_null() || len>isize::MAX as usize{return FAIL}
    if op!=0 && (len==0 || buf.is_null()){return FAIL}
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(||{
        let mut fd=Transport(socket);
        let t=unsafe{&mut (*s).0};
        let done=unsafe{&mut *n};
        if *done>len{return FAIL}
        if op==2 {
            // Go writers are allowed to share immutable byte slices across
            // different connections. Never manufacture &mut [u8] for them.
            let plain=unsafe{std::slice::from_raw_parts(buf.cast_const(),len)};
            loop {
                let status=drain(t,&mut fd);
                if status!=DONE{return status}
                if *done==len{return DONE}
                let end=len.min(*done+16384);
                match t.writer().write(&plain[*done..end]){
                    Ok(0)|Err(_)=>return FAIL,
                    Ok(k)=>*done+=k,
                }
            }
        }
        let bytes=if op==0{&mut [][..]}else{unsafe{std::slice::from_raw_parts_mut(buf,len)}};
        progress(t,&mut fd,op,bytes,done)
    })).unwrap_or(FAIL)
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_site_close(s:*mut Session,socket:i32) {
    if !s.is_null() && socket>=0{
        let _=std::panic::catch_unwind(std::panic::AssertUnwindSafe(||{
            let t=unsafe{&mut (*s).0};
            t.send_close_notify();
            let _=drain(t,&mut Transport(socket));
        }));
    }
}

#[cfg(test)]
mod transport_tests{
    use super::*;
    use std::os::unix::net::UnixStream;
    use std::os::fd::AsRawFd;
    use std::io::IoSlice;

    #[test]
    fn gathers_a_bounded_prefix_and_ignores_empty_slices(){
        let (tx,mut rx)=UnixStream::pair().unwrap();
        rx.set_nonblocking(true).unwrap();
        let mut sink=Transport(tx.as_raw_fd());
        let data:Vec<u8>=(1..=49).collect();
        let mut parts:Vec<IoSlice<'_>>=Vec::new();
        parts.push(IoSlice::new(&[]));
        for x in data.chunks(2){
            parts.push(IoSlice::new(x));
            parts.push(IoSlice::new(&[]));
        }
        assert_eq!(sink.write_vectored(&[]).unwrap(),0);
        assert_eq!(sink.write_vectored(&[IoSlice::new(&[]);3]).unwrap(),0);
        let mut left=&mut parts[..];
        let mut pos=0;
        while pos<data.len(){
            let wrote=sink.write_vectored(left).unwrap();
            assert!(wrote>0 && wrote<=32);
            IoSlice::advance_slices(&mut left,wrote);
            pos+=wrote;
        }
        let mut actual=[0;49];
        rx.read_exact(&mut actual).unwrap();
        assert_eq!(actual.as_slice(),&data);
        assert_eq!(rx.read(&mut actual).unwrap_err().kind(),io::ErrorKind::WouldBlock);
    }

    #[test]
    fn resumes_after_backpressure_without_losing_or_duplicating_bytes(){
        let (tx,mut rx)=UnixStream::pair().unwrap();
        rx.set_nonblocking(true).unwrap();
        let mut sink=Transport(tx.as_raw_fd());
        let sock=tx.as_raw_fd();
        let small:libc::c_int=4096;
        assert_eq!(unsafe{libc::setsockopt(sock,libc::SOL_SOCKET,libc::SO_SNDBUF,
            (&small as *const libc::c_int).cast(),std::mem::size_of_val(&small) as _)},0);
        let data:Vec<u8>=(0..1_002_159).map(|i|(i%251) as u8).collect();
        let mut parts=data.chunks(7319).map(IoSlice::new).collect::<Vec<_>>();
        let mut pending=&mut parts[..];
        let mut received=Vec::new();
        let mut again=0;
        let mut tmp=[0;4819];
        while !pending.is_empty(){
            match sink.write_vectored(pending){
                Ok(k)=>{
                    assert!(k>0);
                    IoSlice::advance_slices(&mut pending,k)
                }
                Err(e) if e.kind()==io::ErrorKind::WouldBlock=>{
                    again+=1;
                    let k=rx.read(&mut tmp).unwrap();
                    assert!(k>0);
                    received.extend_from_slice(&tmp[..k]);
                }
                Err(e)=>panic!("{e}"),
            }
        }
        tx.shutdown(std::net::Shutdown::Write).unwrap();
        rx.read_to_end(&mut received).unwrap();
        assert!(again>10);
        assert_eq!(received.len(),data.len());
        assert_eq!(received,data);
    }

    #[test]
    fn failed_peer_write_is_an_error_and_never_raises_sigpipe(){
        let (tx,rx)=UnixStream::pair().unwrap();
        drop(rx);
        let mut sink=Transport(tx.as_raw_fd());
        assert!(sink.write_vectored(&[IoSlice::new(b"first"),IoSlice::new(b"tail")]).is_err());
    }
}
