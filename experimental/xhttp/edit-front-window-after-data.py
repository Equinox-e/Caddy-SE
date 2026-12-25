"""Defer an inline XHTTP upload's extra receive credit until it has used the window."""
from difflib import unified_diff
from pathlib import Path
import sys

work = Path(sys.argv[1])
patch = []

def once(text, old, new):
    assert text.count(old) == 1, old
    return text.replace(old, new, 1)

def change(name, edit):
    path = work / name
    original = path.read_text(encoding="utf-8")
    modified = edit(original)
    path.write_text(modified, encoding="utf-8", newline="\n")
    patch.extend(unified_diff(original.splitlines(keepends=True),
                              modified.splitlines(keepends=True), f"a/{name}", f"b/{name}"))

def frontend(text):
    return once(text, '''            static FRONT_WINDOW_256: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
                std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_FRONT_WINDOW_256")
                    .is_some_and(|mode| mode == "1")
            });
            if *FRONT_WINDOW_256 {
                // There is at most one inline upload slot per frontend connection.
                // Keep the connection window and the remaining streams unchanged.
                request.body_mut().promote_stream_window_256();
                static REPORTED: AtomicBool = AtomicBool::new(false);
                if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                    eprintln!("requested a 256 KiB receive window for an inline XHTTP upload");
                }
            }''','''            static FRONT_WINDOW_256: std::sync::LazyLock<u8> = std::sync::LazyLock::new(|| {
                match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_FRONT_WINDOW_256").as_deref() {
                    Ok("1") => 1,
                    Ok("2") => 2,
                    _ => 0,
                }
            });
            match *FRONT_WINDOW_256 {
                1 => {
                    // There is at most one inline upload slot per frontend connection.
                    // Keep the connection window and the remaining streams unchanged.
                    request.body_mut().promote_stream_window_256();
                    static REPORTED: AtomicBool = AtomicBool::new(false);
                    if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                        eprintln!("requested a 256 KiB receive window for an inline XHTTP upload");
                    }
                }
                2 => request.body_mut().promote_stream_window_256_after(48 * 1024),
                _ => {}
            }''')

def share(text):
    text = once(text, '''pub struct RecvStream {
    inner: FlowControl,
}''','''pub struct RecvStream {
    inner: FlowControl,
    bytes_before_window_promotion: u16,
}''')
    text = once(text, "        RecvStream { inner }",
                "        RecvStream { inner, bytes_before_window_promotion: 0 }")
    text = once(text, '''        self.inner.inner.poll_data_and_release(cx)
    }''','''        let next = self.inner.inner.poll_data_and_release(cx);
        if self.bytes_before_window_promotion != 0 {
            if let Poll::Ready(Some(Ok((data, end)))) = &next {
                if *end {
                    self.bytes_before_window_promotion = 0;
                } else {
                    let received = u16::try_from(data.len()).unwrap_or(u16::MAX);
                    self.bytes_before_window_promotion = self.bytes_before_window_promotion.saturating_sub(received);
                    if self.bytes_before_window_promotion == 0 {
                        self.promote_stream_window_256();
                        static REPORTED: AtomicBool = AtomicBool::new(false);
                        if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                            eprintln!("requested a 256 KiB window after consuming inline XHTTP upload DATA");
                        }
                    }
                }
            }
        }
        next
    }''')
    return once(text, '''    pub fn promote_stream_window_256(&mut self) {
        self.inner.inner.promote_stream_window(true);
    }''','''    pub fn promote_stream_window_256(&mut self) {
        self.inner.inner.promote_stream_window(true);
    }

    /// Promote an active stream after consuming this many bytes via poll_data_and_release.
    #[doc(hidden)]
    pub fn promote_stream_window_256_after(&mut self, received: u16) {
        self.bytes_before_window_promotion = received;
    }''')

change("src/front.rs", frontend)
change("h2/src/share.rs", share)
Path(sys.argv[2]).write_text("".join(patch),encoding="utf-8",newline="\n")
