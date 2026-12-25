"""Queue at most one immediately ready XHTTP upload DATA before the eager origin poll."""
from difflib import unified_diff
from pathlib import Path
import sys

direct = Path(sys.argv[1]) / "src/direct.rs"
original = direct.read_text(encoding="utf-8")
text = original

def once(old, new):
    global text
    assert text.count(old) == 1, old
    text = text.replace(old, new, 1)

once("use std::sync::atomic::{AtomicUsize, Ordering};",
     "use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};")
once("    contiguous_origin_data: Option<u16>,", "    contiguous_origin_data: Option<u16>,\n    ready_upload_pair: bool,")
once("            contiguous_origin_data: match std::env::var(", '''            ready_upload_pair: eager_upload
                && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_READY_UPLOAD_PAIR")
                    .is_some_and(|mode| mode == "1"),
            contiguous_origin_data: match std::env::var(''')
once("        let mut upload = Box::pin(forward_body_from(inbound, stream, None, None, move || {",
     '''        let ready_upload_pair = self.ready_upload_pair && long_xhttp_post && driver.is_some();
        let mut upload = Box::pin(forward_body(inbound, stream, None, None, ready_upload_pair, move || {''')
once('''pub async fn forward_body_from(
    mut inbound: Body,''','''pub async fn forward_body_from(
    inbound: Body,
    stream: SendStream<Bytes>,
    first: Option<Result<Frame<Bytes>, BoxError>>,
    terminal_wait: Option<crate::tail_clock::TerminalWait<'_>>,
    on_frame_queued: impl FnMut(),
) -> Result<(), BoxError> {
    forward_body(inbound, stream, first, terminal_wait, false, on_frame_queued).await
}

async fn forward_body(
    mut inbound: Body,''')
once('''    mut terminal_wait: Option<crate::tail_clock::TerminalWait<'_>>,
    mut on_frame_queued: impl FnMut(),''','''    mut terminal_wait: Option<crate::tail_clock::TerminalWait<'_>>,
    ready_upload_pair: bool,
    mut on_frame_queued: impl FnMut(),''')
once('''                if should_drive {
                    on_frame_queued();
                }
                if end {''','''                if should_drive {
                    if ready_upload_pair && !end {
                        // Only the current poll may supply the next frame. Flush
                        // the first frame before yielding on input or capacity.
                        match poll_fn(|cx| Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))).await {
                            Poll::Pending => {}
                            Poll::Ready(None) => {
                                on_frame_queued();
                                stream.send_data(Bytes::new(), true)?;
                                return Ok(());
                            }
                            Poll::Ready(Some(next)) => {
                                match try_queue_upload_pair(&mut stream, next, inbound.is_end_stream())? {
                                    Some(next) => first = Some(next),
                                    None => {
                                        record_ready_upload_pair();
                                        end = inbound.is_end_stream();
                                    }
                                }
                            }
                        }
                    }
                    on_frame_queued();
                }
                if end {''')
once('''pub struct Downstream {''','''fn try_queue_upload_pair(
    stream: &mut SendStream<Bytes>,
    next: Result<Frame<Bytes>, BoxError>,
    end: bool,
) -> Result<Option<Result<Frame<Bytes>, BoxError>>, BoxError> {
    let frame = match next {
        Ok(frame) => frame,
        Err(error) => return Ok(Some(Err(error))),
    };
    let mut data = match frame.into_data() {
        Ok(data) => data,
        Err(frame) => return Ok(Some(Ok(frame))),
    };
    if !data.is_empty() && data.len() <= PACKET_FRAME_LIMIT
        && stream.try_send_reserved(&mut data, end)?
    {
        return Ok(None);
    }
    Ok(Some(Ok(Frame::data(data))))
}

fn record_ready_upload_pair() {
    static REPORTED: AtomicBool = AtomicBool::new(false);
    if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
        eprintln!("queued two ready XHTTP upload frames before one origin poll");
    }
}

pub struct Downstream {''')
direct.write_text(text, encoding="utf-8", newline="\n")
Path(sys.argv[2]).write_text("".join(unified_diff(original.splitlines(keepends=True),
    text.splitlines(keepends=True), "a/src/direct.rs", "b/src/direct.rs")), encoding="utf-8", newline="\n")
