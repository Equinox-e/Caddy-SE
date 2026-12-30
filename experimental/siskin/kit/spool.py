"""Capped ready reads, larger negotiated DATA, optional receive credit.
Apply only on top of the measured 398f43e5 source archive.
"""
import hashlib
from pathlib import Path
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
 print('flow-spool',p,hashlib.sha256(p.read_bytes()).hexdigest())
patch('src/direct.rs','6881e7ae823c9552fd15f968b1183cd1c130b03cb4e7004ea0f53ac00e61508b')
single('        Ok("512") => CONNECTION_WINDOW,','''        Ok("512") => CONNECTION_WINDOW,
        Ok("1024") => 1024 * 1024,
        Ok("2048") => 2048 * 1024,
        Ok("4096") => 4096 * 1024,''')
single('pub const PACKET_FRAME_LIMIT:','''// Do not sleep, delay a flush after Pending, or assume send credit.
// This bounds additional work even if a long stream is continuously ready.
static READY_ORIGIN_FRAMES: LazyLock<usize> = LazyLock::new(|| {
    match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_READY_FRAMES").as_deref() {
        Ok("4") => 4,
        Ok("8") => 8,
        _ => 2,
    }
});
pub const PACKET_FRAME_LIMIT:''')
single('            .initial_connection_window_size(CONNECTION_WINDOW)','''            .initial_connection_window_size(if self.eager_upload
                && self.promote_origin_window_256 && *INITIAL_XHTTP > CONNECTION_WINDOW
            {
                // A larger per-stream window cannot multiply the connection budget.
                (*INITIAL_XHTTP).min(2 * CONNECTION_WINDOW)
            } else {
                CONNECTION_WINDOW
            })''')
single('        Ok("4") => 4,\n        _ => 1,','''        Ok("4") => 4,
        Ok("8") => 8,
        _ => 1,''')
single('''                                        record_ready_upload_pair();
                                        end = inbound.is_end_stream();''','''                                        record_ready_upload_pair();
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
                                        }''')
single('    cached: Vec<Mutex<Cached>>,','''    cached: Vec<Mutex<Cached>>,
    rotate_long: bool,
    next_long: AtomicUsize,''')
single('        Ok("8") => 8,\n        _ => 1,','''        Ok("8") => 8,
        Ok("16") => 16,
        _ => 1,''')
single('            cached,\n            eager_upload,','''            cached,
            rotate_long: eager_upload && std::env::var("CADDY_SE_EXPERIMENT_XHTTP_ROTATE_LONG").is_ok_and(|v| v=="1"),
            next_long: AtomicUsize::new(0),
            eager_upload,''')
single('        let cache = self.cached.get(shard).unwrap_or(&self.cached[0]);','''        // Allocate on demand only. Never change affinity for gRPC or
        // packet-up. A single upload and its response share one peer.
        let cache = if long_xhttp_post && !coalesce_packet && self.rotate_long {
            let idx = self.next_long.fetch_add(1, Ordering::Relaxed) % self.cached.len();
            static LIVE: std::sync::Once = std::sync::Once::new();
            LIVE.call_once(|| eprintln!("using bounded long XHTTP distribution"));
            &self.cached[idx]
        } else {
            self.cached.get(shard).unwrap_or(&self.cached[0])
        };''')
output()
patch('h2/src/codec/framed_write.rs','b480ebebf3034c32baacb1b0264f5e2936ad52b2385e7795c1c5b1227f692b23')
single('    origin_tail: Option<(u32, u16)>,','''    origin_tail: Option<(u32, u16)>,
    wide_origin: bool,''')
single('                origin_tail: None,','''                origin_tail: None,
                wide_origin: false,''')
single('        self.encoder.pack_ready_origin = true;','''        self.encoder.pack_ready_origin = true;
        self.encoder.wide_origin =
            std::env::var("CADDY_SE_EXPERIMENT_H2_ORIGIN_JOIN_32").is_ok_and(|v| v == "1");''')
single('                let join = prior.and_then(|(id, count)| {','''                let limit = if self.wide_origin { 32 * 1024 } else { frame::DEFAULT_MAX_FRAME_SIZE as usize };
                let join = prior.and_then(|(id, count)| {''')
single('(frame::DEFAULT_MAX_FRAME_SIZE as usize).min(self.max_frame_size())','limit.min(self.max_frame_size())')
single('                        let end = prefix - first;','''                        if first + len > frame::DEFAULT_MAX_FRAME_SIZE as usize {
                            static HIT: std::sync::Once = std::sync::Once::new();
                            HIT.call_once(|| eprintln!("joined two ready HTTP/2 DATA frames above 16 KiB"));
                        }
                        let end = prefix - first;''')
single('                    if pack && v.head().flag() == 0 {','''                    if (pack || (self.pack_ready_origin && self.wide_origin && contiguous))
                        && v.head().flag() == 0
                    {''')
single('    wide_origin: bool,','''    wide_origin: bool,
    retain_origin: bool,
    inspect_origin: bool,''')
single('                wide_origin: false,','''                wide_origin: false,
                retain_origin: false,
                inspect_origin: false,''')
single('        self.encoder.pack_ready_origin = true;','''        self.encoder.pack_ready_origin = true;
        self.encoder.retain_origin =
            std::env::var("CADDY_SE_EXPERIMENT_ORIGIN_RUN").is_ok_and(|v| v == "1");
        self.encoder.inspect_origin =
            std::env::var("CADDY_SE_EXPERIMENT_ORIGIN_COUNTS").is_ok_and(|v| v == "1");''')
single('                if join.is_some() || (len >= self.chain_threshold && !contiguous && !pack) {','''                // Extend only while more output is already schedulable. A DATA
                // frame was charged in full before reaching this point. Partial
                // writes always invalidate origin_tail. Reserve space for the
                // final zero-copy chain. The limit covers MORE than one DATA,
                // never a single payload beyond the peer's negotiated limit.
                let gather = self.retain_origin && self.queued_after_data
                    && len >= self.chain_threshold && self.buf.position() == 0
                    && prefix + frame::HEADER_LEN + len + self.min_buffer_capacity <= 32 * 1024
                    && v.head().flag()==0;
                if self.inspect_origin {
                    use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
                    static COUNTS: [AtomicU64;20] = [const { AtomicU64::new(0) };20];
                    let which = match len {
                        0 => 1, 1..=255 => 2, 256..=4095 => 3, 4096 => 4,
                        4097..=8191 => 5, 8192 => 6, 8193..=16383 => 7,
                        16384 => 8, _ => 9,
                    };
                    COUNTS[which].fetch_add(1,Relaxed);
                    for (n,test) in [self.queued_after_data, prefix!=0, pack, contiguous,
                        prior.is_some(), prior.is_some_and(|(id,_)| id==u32::from(v.stream_id())),
                        join.is_some(), gather, gather && join.is_some(),
                        join.is_some_and(|n| n+len>16384)].into_iter().enumerate() {
                        if test { COUNTS[10+n].fetch_add(1,Relaxed); }
                    }
                    let num = COUNTS[0].fetch_add(1,Relaxed)+1;
                    if num % 4096 == 0 {
                        eprintln!("SE_ORIGIN_COUNTS {} {:?}", self.max_frame_size(),
                                  std::array::from_fn::<u64,20,_>(|i| COUNTS[i].load(Relaxed)));
                    }
                }
                if gather {
                    self.buf.get_mut().reserve(frame::HEADER_LEN+len+self.min_buffer_capacity);
                    let count = if let Some(first) = join {
                        let head = v.head();
                        let end = prefix - first;
                        let mut saved = &mut self.buf.get_mut()[end-frame::HEADER_LEN..end];
                        head.encode(first + len, &mut saved);
                        self.buf.get_mut().put(v.payload_mut());
                        static HIT: std::sync::Once = std::sync::Once::new();
                        HIT.call_once(|| eprintln!("retained a joined HTTP/2 DATA for queued output"));
                        len + first
                    } else {
                        v.encode_chunk(self.buf.get_mut());
                        len
                    };
                    assert_eq!(v.payload().remaining(),0);
                    self.origin_tail = Some((u32::from(v.stream_id()),count as u16));
                    self.last_data_frame = Some(v);
                } else if join.is_some() || (len >= self.chain_threshold && !contiguous && !pack) {''')
output()
