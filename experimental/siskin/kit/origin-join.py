from pathlib import Path
Path('src/direct.rs').write_bytes(Path('direct.orig').read_bytes())
Path('src/lib.rs').write_bytes(Path('lib.orig').read_bytes())
Path('h2/src/codec/framed_write.rs').write_bytes(Path('framed_write.orig').read_bytes())
for n in ('h2/src/client.rs','h2/src/codec/mod.rs'):
 p=Path(n)
 base=Path(p.name+'.orig')
 if base.is_file():
  p.write_bytes(base.read_bytes())
from pathlib import Path
import hashlib
def original(p):
 p=Path(p)
 saved=Path(p.name+'.orig')
 if not saved.exists():
  assert 'pack_ready_origin' not in p.read_text()
  saved.write_bytes(p.read_bytes())
 return saved.read_text()
def repl(s,a,b):
 assert s.count(a)==1,a
 return s.replace(a,b)
c='h2/src/client.rs'
s=original(c)
s=repl(s,'    contiguous_default_data: Option<u16>,','    pack_ready_origin: bool,\n    contiguous_default_data: Option<u16>,')
s=repl(s,'            contiguous_default_data: None,','            pack_ready_origin: false,\n            contiguous_default_data: None,')
s=repl(s,'    /// Coalesce one full DATA frame after at most max_prefix serialized bytes.', '''    /// Combine queued origin DATA when the existing buffer has room.
    #[doc(hidden)]
    pub fn pack_ready_origin(&mut self) -> &mut Self {
        self.pack_ready_origin = true;
        self
    }

    /// Coalesce one full DATA frame after at most max_prefix serialized bytes.''')
s=repl(s,'        if let Some(max_prefix) = builder.contiguous_default_data {','''        if builder.pack_ready_origin {
            codec.enable_ready_origin();
        }
        if let Some(max_prefix) = builder.contiguous_default_data {''')
Path(c).write_text(s)
c='h2/src/codec/mod.rs'
s=original(c)
s=repl(s,'    pub(crate) fn set_contiguous_default_data(','''    pub(crate) fn enable_ready_origin(&mut self) {
        self.framed_write().enable_ready_origin();
    }

    pub(crate) fn set_contiguous_default_data(''')
Path(c).write_text(s)
c='h2/src/codec/framed_write.rs'
s=Path('framed_write.orig').read_text()
assert hashlib.sha256(s.encode()).hexdigest()=='3b2b37cceba4de73032ea975aed9c2a1e8cdc0288b63b0a494b38bf9916c0b67'
s=repl(s,'    contiguous_default_data: Option<ContiguousData>,','    pack_ready_origin: bool,\n    contiguous_default_data: Option<ContiguousData>,')
s=repl(s,'                contiguous_default_data: None,','                pack_ready_origin: false,\n                contiguous_default_data: None,')
s=repl(s,'    pub(crate) fn set_contiguous_default_data(','''    pub(crate) fn enable_ready_origin(&mut self) {
        self.encoder.pack_ready_origin = true;
    }

    pub(crate) fn set_contiguous_default_data(''')
s=repl(s,'                if len >= self.chain_threshold && !contiguous {','''                // Only an upstream client can opt in. Never wait for another
                // frame or grow the existing encoder to take this path. Leave
                // enough room for a following frame header and the usual chain.
                let pack = self.pack_ready_origin
                    && self.queued_after_data
                    && self.buf.position() == 0
                    && len >= self.chain_threshold
                    && prefix + frame::HEADER_LEN + len + self.min_buffer_capacity
                        <= self.buf.get_ref().capacity().min(DEFAULT_BUFFER_CAPACITY);
                if len >= self.chain_threshold && !contiguous && !pack {''')
Path(c).write_text(s)
c='src/direct.rs'
s=Path(c).read_text()
s=repl(s,'            .contiguous_default_data(self.contiguous_origin_data)','            .contiguous_default_data(self.contiguous_origin_data)\n            .pack_ready_origin()')
Path(c).write_text(s)
# Keep the stream scheduler and its slice/capacity accounting unchanged.
p=Path('h2/src/codec/framed_write.rs')
s=p.read_text()
s=repl(s,'    pack_ready_origin: bool,','    pack_ready_origin: bool,\n    origin_tail: Option<(u32, u16)>,')
s=repl(s,'                pack_ready_origin: false,','                pack_ready_origin: false,\n                origin_tail: None,')
s=repl(s,'        let span = tracing::trace_span!("FramedWrite::flush");','''        // An attempted write invalidates the combination opportunity,
        // even if the socket returns Pending without advancing the cursor.
        self.encoder.origin_tail = None;
        let span = tracing::trace_span!("FramedWrite::flush");''')
s=repl(s,'        match item {','''        // Any intervening frame, including a control frame, breaks adjacency.
        let prior = self.origin_tail.take();
        match item {''')
s=repl(s,'                if len >= self.chain_threshold && !contiguous && !pack {','''                // Both payloads have been granted stream and connection
                // credit. Only an unflushed, unpadded DATA with no flags
                // can precede this one. Serialize the second payload via
                // the standard chain and keep its END_STREAM flag.
                let join = prior.and_then(|(id, count)| {
                    let n = usize::from(count);
                    (self.buf.position() == 0
                        && prefix >= n + frame::HEADER_LEN
                        && id == u32::from(v.stream_id())
                        && v.head().flag() & !1 == 0
                        && len >= self.chain_threshold
                        && n + len <= (frame::DEFAULT_MAX_FRAME_SIZE as usize).min(self.max_frame_size()))
                        .then_some(n)
                });
                if join.is_some() || (len >= self.chain_threshold && !contiguous && !pack) {''')
s=repl(s,'                    head.encode(len, self.buf.get_mut());','''                    if let Some(first) = join {
                        let end = prefix - first;
                        let mut saved = &mut self.buf.get_mut()[end-frame::HEADER_LEN..end];
                        head.encode(first + len, &mut saved);
                    } else {
                        head.encode(len, self.buf.get_mut());
                    }''')
s=repl(s,'                    v.encode_chunk(self.buf.get_mut());','''                    if pack && v.head().flag() == 0 {
                        self.origin_tail = Some((u32::from(v.stream_id()), len as u16));
                    }
                    v.encode_chunk(self.buf.get_mut());''')
p.write_text(s)
