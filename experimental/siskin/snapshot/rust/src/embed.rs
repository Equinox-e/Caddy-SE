// The Caddy accept loop owns this handle. Every submitted descriptor is
// consumed, including admission errors. No Go pointer survives the call.
use std::os::fd::{OwnedFd, FromRawFd};
use std::ffi::{CStr, c_char};
use tokio::sync::mpsc;

mod se_tls;
pub struct Engine(mpsc::Sender<(OwnedFd,Bytes)>);

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_start(values: *const *const c_char) -> *mut Engine {
    std::panic::catch_unwind(|| {
        let mut options = HashMap::new();
        for (i,key) in ["-grpc","-xhttp","-fallback","-grpc-prefix","-xhttp-path","-certificate","-key"].iter().enumerate() {
            let value = unsafe { CStr::from_ptr(*values.add(i)) }.to_str().ok()?;
            options.insert(key.to_string(),value.to_owned());
        }
        for key in ["-direct-h2","-direct-front","-join-xhttp-streams","-eager-xhttp-upload","-coalesce-packets"] {
            options.insert(key.to_owned(),"on".to_owned());
        }
        options.insert("-inline-streams".to_owned(),"xhttp-duplex-packet-download".to_owned());
        let (ready,result)=std::sync::mpsc::sync_channel(1);
        let (tx,rx)=mpsc::channel(256);
        std::thread::Builder::new().name("se-xhttp".into()).spawn(move || {
            let Ok(rt)=tokio::runtime::Builder::new_current_thread().enable_all().build() else { return };
            if let Err(e)=rt.block_on(run_embedded(options,rx,ready)) {
                eprintln!("XHTTP engine: {e}");
            }
        }).ok()?;
        result.recv_timeout(Duration::from_secs(5)).ok()?;
        Some(Box::into_raw(Box::new(Engine(tx))))
    }).ok().flatten().unwrap_or(std::ptr::null_mut())
}

#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_submit(handle:*const Engine, fd:i32, prefix:*const u8, size:usize) -> i32 {
    let owned=unsafe { OwnedFd::from_raw_fd(fd) };
    if size>65536 || (size!=0 && prefix.is_null()){return 3}
    let ahead=if size==0 { Bytes::new() } else {
        Bytes::copy_from_slice(unsafe {std::slice::from_raw_parts(prefix,size)})
    };
    match unsafe { &*handle }.0.try_send((owned,ahead)) {
        Ok(())=>0,
        Err(mpsc::error::TrySendError::Full(_))=>1,
        Err(mpsc::error::TrySendError::Closed(_))=>2,
    }
}

// Stop accepting new connections. Existing streams keep their runtime until
// their parent connection finishes, even during overlapping config reloads.
#[unsafe(no_mangle)]
pub unsafe extern "C" fn se_drain(handle:*mut Engine) {
    drop(unsafe { Box::from_raw(handle) });
}

// Bound to one accepted socket. Only the pools and route configuration are
// shared between clients. Never take identity from an incoming HTTP header.
struct ConnectionRouter {
    routes: Arc<Router>,
    peer: HeaderValue,
    scheme: HeaderValue,
}
impl std::ops::Deref for ConnectionRouter {
    type Target = Router;
    fn deref(&self) -> &Router { &self.routes }
}
impl ConnectionRouter {
    fn new(routes: Arc<Router>, socket: &TcpStream, secure: bool) -> io::Result<Self> {
        let ip = socket.peer_addr()?.ip().to_canonical();
        let peer = HeaderValue::from_str(&ip.to_string())
            .map_err(|_| io::Error::other("invalid TCP peer address"))?;
        let scheme = HeaderValue::from_static(if secure { "https" } else { "http" });
        Ok(Self { routes, peer, scheme })
    }
}
