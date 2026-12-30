from pathlib import Path
import hashlib
assert __debug__
p=Path("src/direct.rs")
assert hashlib.sha256(p.read_bytes()).hexdigest()=="cf1559de69bf9c65ce41befe54b7bb7e6d3edbbfc4be1443eadd5b6c80a35616"
src=p.read_text()
def single(a,b):
 global src
 assert src.count(a)==1,a
 src=src.replace(a,b)
single('pub const CONNECTION_WINDOW: u32 = 512 * 1024;', '''pub const CONNECTION_WINDOW: u32 = 512 * 1024;

// This pool is used only for the local XHTTP upstream. Peers still
// share the exact same connection credit. No changes on the public
// listener or the gRPC pool. Opt out for the original late promotion.
static INITIAL_XHTTP: LazyLock<u32> = LazyLock::new(|| {
    match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_INITIAL_KIB").as_deref() {
        Ok("256") => 256 * 1024,
        Ok("512") => CONNECTION_WINDOW,
        _ => 0,
    }
});''')
single('''        let (sender, connection) = h2::client::Builder::new()
            .initial_connection_window_size(CONNECTION_WINDOW)''','''        let mut builder = h2::client::Builder::new();
        if self.eager_upload && self.promote_origin_window_256 && *INITIAL_XHTTP != 0 {
            builder.initial_window_size(*INITIAL_XHTTP);
        }
        let (sender, connection) = builder
            .initial_connection_window_size(CONNECTION_WINDOW)''')
single('''                receive.promote_stream_window_256();''','''                if !self.eager_upload || *INITIAL_XHTTP == 0 {
                    receive.promote_stream_window_256();
                }''')
single('eprintln!("requested a 256 KiB receive window for a long XHTTP origin stream");','eprintln!("XHTTP origin stream window policy active");')
p.write_bytes(src.encode())
print("flow-direct",hashlib.sha256(p.read_bytes()).hexdigest())
