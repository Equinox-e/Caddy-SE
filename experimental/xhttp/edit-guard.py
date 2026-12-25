"""Restrict front pair buffering to an already credited DATA on the same stream."""
from pathlib import Path
from difflib import unified_diff
import sys
tree,patch=map(Path,sys.argv[1:])
diff=[]
def modify(file,a,b,expected=1):
 p=tree/file
 src=p.read_text(encoding="utf-8")
 assert src.count(a)==expected,(file,a,src.count(a))
 dst=src.replace(a,b)
 p.write_text(dst,encoding='utf8',newline='\n')
 diff.extend(unified_diff(src.splitlines(True),dst.splitlines(True),'a/'+file,'b/'+file))
streams='h2/src/proto/streams/'
modify(streams+'buffer.rs','    pub fn pop_front<T>',"""    pub(super) fn peek<'a, T>(&self, buf: &'a Buffer<T>) -> Option<&'a T> {
        self.indices.map(|indices| &buf.slab[indices.head].value)
    }

    pub fn pop_front<T>""")
modify(streams+'store.rs','    pub fn pop_if<',"""    pub(super) fn first_key(&self) -> Option<Key> {
        self.indices.map(|indices| indices.head)
    }

    pub fn pop_if<""")
writer='h2/src/codec/framed_write.rs'
codec='h2/src/codec/mod.rs'
for f in [writer,codec,'h2/src/proto/connection.rs','h2/src/server.rs']:
 modify(f,'fn set_contiguous_front_data(&mut self)','fn set_contiguous_front_data(&mut self, guarded: bool)')
 if f!=writer:modify(f,'.set_contiguous_front_data();','.set_contiguous_front_data(guarded);')
modify(writer,'    Front,','    Front(bool),')
modify(writer,'= Some(ContiguousData::Front);','= Some(ContiguousData::Front(guarded));')
modify(writer,'Some(ContiguousData::Front) =>','Some(ContiguousData::Front(_)) =>')
modify(writer,'Some(ContiguousData::Front))','Some(ContiguousData::Front(_)))',2)
modify(writer,'    pub(crate) fn mark_pending_output',"""    pub(crate) fn guard_front_pair(&self) -> bool {
        matches!(self.encoder.contiguous_default_data, Some(ContiguousData::Front(true)))
    }

    pub(crate) fn mark_pending_output""")
modify(codec,'    pub(crate) fn mark_pending_output',"""    pub(crate) fn guard_front_pair(&mut self) -> bool {
        self.framed_write().guard_front_pair()
    }

    pub(crate) fn mark_pending_output""")
modify(streams+'prioritize.rs','                    dst.mark_pending_output(!self.pending_send.is_empty());',"""                    // Read-only hint. Leave scheduler order and all credit accounting intact.
                    let mut pair = !self.pending_send.is_empty();
                    if pair && dst.guard_front_pair() {
                        let full = crate::frame::DEFAULT_MAX_FRAME_SIZE;
                        // At least the non-vectored codec chain threshold, even if the
                        // scheduler splits the next payload to respect stream credit.
                        let min_next = 1024u32;
                        pair = match &frame {
                            Frame::Data(current)
                                if self.pending_open.is_empty()
                                    && !current.is_end_stream()
                                    && current.payload().remaining() == full as usize
                                    && current.payload().inner.get_ref().remaining() == full as usize
                                    && self.pending_send.first_key() == Some(current.payload().stream)
                                    && self.flow.window_size() >= min_next => {
                                let next = &store[current.payload().stream];
                                !next.state.is_scheduled_reset()
                                    && next.send_flow.available().as_size() >= min_next
                                    && next.send_flow.window_size() >= min_next
                                    && matches!(next.pending_send.peek(buffer), Some(Frame::Data(data))
                                        if data.payload().remaining() >= min_next as usize)
                            }
                            _ => false,
                        };
                    }
                    dst.mark_pending_output(pair);""")
modify('src/front.rs','''    static CONTIGUOUS_FRONT_DATA: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_FRONT_QUEUED_PAIR").is_some_and(|mode| mode == "1")
    });
    if *CONTIGUOUS_FRONT_DATA {
        connection.set_contiguous_front_data();
    }''','''    static FRONT_PAIR: std::sync::LazyLock<Option<bool>> = std::sync::LazyLock::new(|| {
        match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_FRONT_QUEUED_PAIR").as_deref() {
            Ok("1") => Some(false),
            Ok("2") => Some(true),
            _ => None,
        }
    });
    if let Some(guarded) = *FRONT_PAIR {
        connection.set_contiguous_front_data(guarded);
    }''')
modify('src/front.rs','            connection.set_contiguous_front_data();','            connection.set_contiguous_front_data(true);')
modify("src/front.rs",'''    let adaptive_response = tagged_response && std::env::var_os("CADDY_SE_EXPERIMENT_ADAPTIVE_RESPONSE_PRIORITY")
        .is_some_and(|mode| mode == "1");
    let active_responses = adaptive_response.then_some(&ACTIVE_INLINE_RESPONSES);
    let mixed_response_wake = adaptive_response''','''    let response_policy = std::env::var("CADDY_SE_EXPERIMENT_ADAPTIVE_RESPONSE_PRIORITY").ok();
    let adaptive_response = tagged_response && response_policy.as_deref() == Some("1");
    let active_responses = adaptive_response.then_some(&ACTIVE_INLINE_RESPONSES);
    // Mode 2 keeps the lone response fast until another request overlaps.
    let mixed_response_wake = tagged_response && matches!(response_policy.as_deref(), Some("1" | "2"))''')
modify("h2/src/share.rs",'''        let priority = self.active_responses.is_none_or(|active| active.load(Ordering::Acquire) >= 2);
        if !priority && !self.mixed_response.as_ref().is_some_and(|mixed| mixed.load(Ordering::Acquire)) {''','''        let mixed = self.mixed_response.as_ref().is_some_and(|flag| flag.load(Ordering::Acquire));
        let priority = self.active_responses.map_or(!mixed, |active| active.load(Ordering::Acquire) >= 2);
        if !priority && !mixed {''')
patch.write_text(''.join(diff),encoding='utf8',newline='\n')
