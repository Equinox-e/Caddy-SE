"""Resume the registered body wait after flushing an unpaired XHTTP DATA frame."""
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

once("    ready_upload_pair: bool,\n    inline_origin:", "    ready_upload_pair: UploadPairMode,\n    inline_origin:")
once('''            ready_upload_pair: eager_upload
                && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_READY_UPLOAD_PAIR")
                    .is_some_and(|mode| mode == "1"),''','''            ready_upload_pair: if eager_upload {
                match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_READY_UPLOAD_PAIR").as_deref() {
                    Ok("1") => UploadPairMode::Immediate,
                    Ok("2") => UploadPairMode::ResumePending,
                    _ => UploadPairMode::Disabled,
                }
            } else {
                UploadPairMode::Disabled
            },''')
once("        let ready_upload_pair = self.ready_upload_pair && long_xhttp_post && driver.is_some();",'''        let ready_upload_pair = if long_xhttp_post && driver.is_some() {
            self.ready_upload_pair
        } else {
            UploadPairMode::Disabled
        };''')
once("    forward_body(inbound, stream, first, terminal_wait, false, on_frame_queued).await",'''    forward_body(inbound, stream, first, terminal_wait, UploadPairMode::Disabled, on_frame_queued).await''')
once("    ready_upload_pair: bool,", "    ready_upload_pair: UploadPairMode,")
once('''                    if ready_upload_pair && !end {
                        // Only the current poll may supply the next frame. Flush
                        // the first frame before yielding on input or capacity.
                        match poll_fn(|cx| Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))).await {''','''                    if ready_upload_pair != UploadPairMode::Disabled && !end {
                        // A pending read flushes the first frame before the task
                        // yields. Its existing input waker can then resume the read.
                        let next = if ready_upload_pair == UploadPairMode::ResumePending {
                            let (frame, flushed) = next_frame_or_flush(
                                |cx| Pin::new(&mut inbound).poll_frame(cx),
                                &mut on_frame_queued,
                            ).await;
                            if flushed {
                                if frame.is_none() {
                                    stream.send_data(Bytes::new(), true)?;
                                    return Ok(());
                                }
                                first = frame;
                                continue;
                            }
                            Poll::Ready(frame)
                        } else {
                            poll_fn(|cx| Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))).await
                        };
                        match next {''')
once('''fn try_queue_upload_pair(''','''#[derive(Clone, Copy, PartialEq, Eq)]
enum UploadPairMode {
    Disabled,
    Immediate,
    ResumePending,
}

async fn next_frame_or_flush<T>(
    mut poll_frame: impl FnMut(&mut Context<'_>) -> Poll<T>,
    mut flush: impl FnMut(),
) -> (T, bool) {
    let mut flushed = false;
    poll_fn(|cx| match poll_frame(cx) {
        Poll::Ready(frame) => Poll::Ready((frame, flushed)),
        Poll::Pending => {
            if !flushed {
                flush();
                flushed = true;
            }
            Poll::Pending
        }
    }).await
}

#[cfg(test)]
mod ready_upload_poll_tests {
    use super::*;
    use std::cell::Cell;

    #[test]
    fn pending_upload_flushes_once_and_resumes_with_the_existing_waker() {
        let polls = Cell::new(0);
        let flushes = Cell::new(0);
        let mut next = std::pin::pin!(next_frame_or_flush(
            |_| {
                let count = polls.get() + 1;
                polls.set(count);
                if count < 3 { Poll::Pending } else { Poll::Ready(42) }
            },
            || flushes.set(flushes.get() + 1),
        ));
        let mut cx = Context::from_waker(Waker::noop());
        assert_eq!(next.as_mut().poll(&mut cx), Poll::Pending);
        assert_eq!((polls.get(), flushes.get()), (1, 1));
        assert_eq!(next.as_mut().poll(&mut cx), Poll::Pending);
        assert_eq!((polls.get(), flushes.get()), (2, 1));
        assert_eq!(next.as_mut().poll(&mut cx), Poll::Ready((42, true)));
        assert_eq!((polls.get(), flushes.get()), (3, 1));
    }

    #[test]
    fn immediately_ready_upload_is_returned_without_flushing() {
        let mut next = std::pin::pin!(next_frame_or_flush(|_| Poll::Ready(42), || {
            panic!("ready frame must remain eligible to be queued with the previous frame");
        }));
        let mut cx = Context::from_waker(Waker::noop());
        assert_eq!(next.as_mut().poll(&mut cx), Poll::Ready((42, false)));
    }
}

fn try_queue_upload_pair(''')
direct.write_text(text, encoding="utf-8", newline="\n")
Path(sys.argv[2]).write_text("".join(unified_diff(original.splitlines(keepends=True),
    text.splitlines(keepends=True), "a/src/direct.rs", "b/src/direct.rs")), encoding="utf-8", newline="\n")
