import hashlib
from pathlib import Path
assert __debug__
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def one(s,a,b):
 assert s.count(a)==1,(a,s.count(a))
 return s.replace(a,b)
p=Path('src/se_tls.rs')
assert sha(p)=="3339eb40a6b080840fe98c1e6f9560a6ab8c846a5974e0c0261a2c3199ab3fd6"
s=p.read_text()
s=one(s,'pub fn acceptor(chain:&str,key:&str) -> Result<TlsAcceptor,Box<dyn std::error::Error>> {','''pub fn acceptor(chain:&str,key:&str) -> Result<TlsAcceptor,Box<dyn std::error::Error>> {
    Ok(TlsAcceptor::from(Arc::new(build_server_config(chain,key)?)))
}
pub(crate) fn build_server_config(chain:&str,key:&str) -> Result<ServerConfig,Box<dyn std::error::Error>> {''')
s=one(s,'Ok(TlsAcceptor::from(Arc::new(cfg)))','Ok(cfg)')
p.write_bytes(s.encode())
print("site",p,sha(p))
p=Path('src/lib.rs')
assert sha(p)=="776f4ff3eb43ad340771fed0382fe21c9d6912d5ce9b39832a8489c810347ad3"
p.write_bytes(one(p.read_text(),'mod se_tls;','mod se_tls;\nmod site;').encode())
print("site",p,sha(p))
p=Path('src/site.rs')
assert not p.exists()
p.write_bytes(r'''// Linux Unix stream adapter. Go retains ownership of the socket, deadlines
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
'''.encode())
print("site",p,sha(p))
