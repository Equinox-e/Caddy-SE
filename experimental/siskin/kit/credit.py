"""Evaluate connection-local origin scheduling. Requires generated spool sources."""
from pathlib import Path
import hashlib
assert __debug__
def patch(file,h):
 global p,src
 p=Path(file)
 assert hashlib.sha256(p.read_bytes()).hexdigest()==h
 src=p.read_text()
def single(old,new):
 global src
 assert src.count(old)==1,(old,src.count(old))
 src=src.replace(old,new)
def output():
 p.write_bytes(src.encode())
 print('flow-credit',p,hashlib.sha256(p.read_bytes()).hexdigest())
patch('src/direct.rs','cfc0abac25ff3f2a246c1c2679574de61a69b2cb4ff8cb0bf47c4b0782a69563')
single('pub const PACKET_FRAME_LIMIT:','''fn response_credit(value: Option<&str>) -> Option<u32> {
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
pub const PACKET_FRAME_LIMIT:''')
single('''        let (sender, connection) = builder
            .initial_connection_window_size''','''        // The non-eager pool handles long gRPC responses on one local peer.
        // Leave the connection window unchanged regardless of the stream count.
        if !self.eager_upload {
            if let Some(size) = *GRPC_CREDIT {
                builder.initial_window_size(size);
                static USED: std::sync::Once = std::sync::Once::new();
                USED.call_once(|| eprintln!("gRPC origin credit {}",size));
            }
        }
        let (sender, connection) = builder
            .initial_connection_window_size''')
single('''        if long_xhttp_post {
            let receive = response.body_mut();''','''        if !self.eager_upload && !long_xhttp_post && *GRPC_BATCH {
            response.body_mut().batch_window_updates_balanced();
            static USED: std::sync::Once = std::sync::Once::new();
            USED.call_once(|| eprintln!("gRPC origin balanced updates"));
        }
        if long_xhttp_post {
            let receive = response.body_mut();''')
output()
patch('h2/src/codec/framed_write.rs','e1e01b1070666c0b8a4aafaebbe6508138c5af984a44bca12f53186f6ed1bcb2')
single('    retain_origin: bool,','''    retain_origin: bool,
    run_limit: u16,''')
single('                retain_origin: false,','''                retain_origin: false,
                run_limit: 32768,''')
single('        self.encoder.inspect_origin =','''        if std::env::var("CADDY_SE_EXPERIMENT_ORIGIN_RUN_KIB").is_ok_and(|v|v=="48") {
            self.encoder.run_limit=49152;
        }
        self.encoder.inspect_origin =''')
single('let limit = if self.wide_origin { 32 * 1024 }','let limit = if self.wide_origin { usize::from(self.run_limit) }')
single('self.min_buffer_capacity <= 32 * 1024','self.min_buffer_capacity <= usize::from(self.run_limit)')
single('                    self.origin_tail = Some((u32::from(v.stream_id()),count as u16));','''                    debug_assert!(count <= usize::from(self.run_limit));
                    self.origin_tail = Some((u32::from(v.stream_id()),count as u16));''')
output()
