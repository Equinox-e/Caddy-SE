"""Promote only an inline long XHTTP upload's frontend receive credit."""
from difflib import unified_diff
from pathlib import Path
import sys

front = Path(sys.argv[1]) / "src/front.rs"
original = front.read_text(encoding="utf-8")
old = '''        if batch_front_credit && inline_upload {
            // Batch credit updates for this stream without changing its window.
            request.body_mut().batch_window_updates();
        }'''
new = '''        if inline_upload {
            static FRONT_WINDOW_256: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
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
            }
            if batch_front_credit {
                request.body_mut().batch_window_updates();
            }
        }'''
assert original.count(old) == 1
modified = original.replace(old, new, 1)
front.write_text(modified, encoding="utf-8", newline="\n")
Path(sys.argv[2]).write_text("".join(unified_diff(original.splitlines(keepends=True),
    modified.splitlines(keepends=True), "a/src/front.rs", "b/src/front.rs")), encoding="utf-8", newline="\n")
