"""Promote just the origin receive window for a long XHTTP stream to 256 KiB."""
from difflib import unified_diff
from pathlib import Path
import sys

work=Path(sys.argv[1])
patch=[]

def once(text,old,new):
    assert text.count(old)==1,old
    return text.replace(old,new,1)

def change(name,edit):
    path=work/name
    original=path.read_text()
    modified=edit(original)
    path.write_text(modified)
    patch.extend(unified_diff(original.splitlines(keepends=True),
                              modified.splitlines(keepends=True),f"a/{name}",f"b/{name}"))

def recv(text):
    text=once(text,'pub fn promote_stream_window(&mut self, stream: &mut store::Ptr, task: &mut Option<Waker>) {',
              '''pub fn promote_stream_window(
        &mut self,
        stream: &mut store::Ptr,
        task: &mut Option<Waker>,
        larger: bool,
    ) {''')
    return once(text,'let increment = 128 * 1024 - DEFAULT_INITIAL_WINDOW_SIZE;',
                '''let target = if larger { 256 * 1024 } else { 128 * 1024 };
        let increment = target - DEFAULT_INITIAL_WINDOW_SIZE;''')

def streams(text):
    text=once(text,'pub fn promote_stream_window(&mut self) {','pub fn promote_stream_window(&mut self, larger: bool) {')
    return once(text,'me.actions.recv.promote_stream_window(&mut stream, &mut me.actions.task);',
                'me.actions.recv.promote_stream_window(&mut stream, &mut me.actions.task, larger);')

def share(text):
    return once(text,'''    pub fn promote_stream_window(&mut self) {
        self.inner.inner.promote_stream_window();
    }''','''    pub fn promote_stream_window(&mut self) {
        self.inner.inner.promote_stream_window(false);
    }

    /// Increase a default-sized, active receive stream to 256 KiB.
    /// The connection window remains unchanged.
    #[doc(hidden)]
    pub fn promote_stream_window_256(&mut self) {
        self.inner.inner.promote_stream_window(true);
    }''')

def direct(text):
    text=once(text,'    promote_receive_window: bool,','    promote_receive_window: bool,\n    promote_origin_window_256: bool,')
    text=once(text,'            promote_receive_window,\n','''            promote_receive_window,
            promote_origin_window_256: promote_receive_window
                && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_ORIGIN_WINDOW_256")
                    .is_some_and(|mode| mode == "1"),
''')
    return once(text,'''            if self.promote_receive_window {
                receive.promote_stream_window();
            }''','''            if self.promote_origin_window_256 {
                receive.promote_stream_window_256();
                static REPORTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
                if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                    eprintln!("requested a 256 KiB receive window for a long XHTTP origin stream");
                }
            } else if self.promote_receive_window {
                receive.promote_stream_window();
            }''')

def main_tests(text):
    start=text.index('    async fn balanced_window_promotion_leaves_the_other_stream_unchanged() {')
    end=text.index('    async fn check_duplex(',start)
    block=text[start:end]
    block=once(block,'''    async fn balanced_window_promotion_leaves_the_other_stream_unchanged() {
        const STANDARD: usize = 65_535;
        const LARGER: usize = 128 * 1024;
''','''    async fn balanced_window_promotion_leaves_the_other_stream_unchanged() {
        verify_window_promotion(false).await;
    }

    #[tokio::test(flavor = "current_thread")]
    async fn origin_256k_window_promotion_leaves_the_other_stream_unchanged() {
        verify_window_promotion(true).await;
    }

    async fn verify_window_promotion(expand: bool) {
        const STANDARD: usize = 65_535;
        let larger=if expand { 256 * 1024 } else { 128 * 1024 };
''').replace("LARGER","larger")
    block=once(block,'''            first.promote_stream_window();
            first.promote_stream_window();''','''            if expand {
                first.promote_stream_window_256();
                first.promote_stream_window_256();
            } else {
                first.promote_stream_window();
                first.promote_stream_window();
            }''')
    return text[:start]+block+text[end:]

change("h2/src/proto/streams/recv.rs",recv)
change("h2/src/proto/streams/streams.rs",streams)
change("h2/src/share.rs",share)
change("src/direct.rs",direct)
change("src/main.rs",main_tests)
Path(sys.argv[2]).write_text("".join(patch))
