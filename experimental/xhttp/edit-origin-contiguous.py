"""Use the existing small-frame encoder path for a bounded upstream DATA frame."""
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
    original = path.read_text()
    modified = edit(original)
    path.write_text(modified)
    patch.extend(unified_diff(original.splitlines(keepends=True),
                              modified.splitlines(keepends=True), f"a/{name}", f"b/{name}"))

def framed_write(text):
    text = once(text, "    chain_threshold: usize,", "    chain_threshold: usize,\n    contiguous_default_data: Option<u16>,")
    text = once(text, "                chain_threshold,\n", "                chain_threshold,\n                contiguous_default_data: None,\n")
    anchor = "    /// Returns `Ready` when `send` is able to accept a frame"
    text = once(text, anchor, '''    pub(crate) fn set_contiguous_default_data(&mut self, max_prefix: u16) {
        self.encoder.contiguous_default_data = Some(max_prefix);
    }

'''+anchor)
    return once(text, "                if len >= self.chain_threshold {", '''                // Keep frame order and bound the combined output size. A
                // partly written prefix always keeps the existing chain path.
                let prefix = self.buf.get_ref().len();
                let contiguous = len == frame::DEFAULT_MAX_FRAME_SIZE as usize
                    && self.buf.position() == 0
                    && self.contiguous_default_data.is_some_and(|max| prefix <= usize::from(max));
                if contiguous {
                    if prefix != 0 {
                        use std::sync::atomic::{AtomicBool, Ordering};
                        static REPORTED_PREFIX: AtomicBool = AtomicBool::new(false);
                        if !REPORTED_PREFIX.load(Ordering::Relaxed) && !REPORTED_PREFIX.swap(true, Ordering::Relaxed) {
                            eprintln!("buffered a full upstream HTTP/2 DATA frame after queued frames");
                        }
                    }
                    use std::sync::atomic::{AtomicBool, Ordering};
                    static REPORTED: AtomicBool = AtomicBool::new(false);
                    if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                        eprintln!("buffered one contiguous upstream HTTP/2 DATA frame");
                    }
                }
                if len >= self.chain_threshold && !contiguous {''')

def codec(text):
    anchor = "    /// Returns `Ready` when the codec can buffer a frame\n    pub fn poll_ready(&mut self, cx: &mut Context) -> Poll<io::Result<()>> {"
    return once(text, anchor, '''    pub(crate) fn set_contiguous_default_data(&mut self, max_prefix: u16) {
        self.framed_write().set_contiguous_default_data(max_prefix);
    }

'''+anchor)

def client(text):
    text = once(text, "pub struct Builder {\n", "pub struct Builder {\n    contiguous_default_data: Option<u16>,\n")
    text = once(text, "        Builder {\n", "        Builder {\n            contiguous_default_data: None,\n")
    text = once(text, "impl Builder {\n", '''impl Builder {
    /// Coalesce one full DATA frame after at most max_prefix serialized bytes.
    #[doc(hidden)]
    pub fn contiguous_default_data(&mut self, max_prefix: Option<u16>) -> &mut Self {
        self.contiguous_default_data = max_prefix;
        self
    }

''')
    return once(text, "        let mut codec = Codec::new(io);", '''        let mut codec = Codec::new(io);
        if let Some(max_prefix) = builder.contiguous_default_data {
            codec.set_contiguous_default_data(max_prefix);
        }''')

def direct(text):
    text = once(text, "    eager_upload: bool,\n", "    eager_upload: bool,\n    contiguous_origin_data: Option<u16>,\n")
    text = once(text, "            eager_upload,\n", '''            eager_upload,
            contiguous_origin_data: match std::env::var("CADDY_SE_EXPERIMENT_XHTTP_CONTIGUOUS_ORIGIN_DATA").as_deref() {
                Ok("2") if eager_upload => Some(512),
                Ok("1") if eager_upload => Some(0),
                _ => None,
            },
''')
    anchor = "            .initial_connection_window_size(CONNECTION_WINDOW)\n"
    text = once(text, anchor, anchor+"            .contiguous_default_data(self.contiguous_origin_data)\n")
    anchor = '''    async fn fragmented_client_data_is_preserved_when_the_socket_blocks() {
        let (client_io, server_io) = tokio::io::duplex(96);
        let (mut client, connection) = h2::client::handshake(client_io).await.unwrap();'''
    return once(text, anchor, '''    async fn fragmented_client_data_is_preserved_when_the_socket_blocks() {
        verify_fragmented_client_data(None).await;
    }

    #[tokio::test(flavor = "current_thread")]
    async fn contiguous_client_data_is_preserved_when_the_socket_blocks() {
        verify_fragmented_client_data(Some(0)).await;
    }

    #[tokio::test(flavor = "current_thread")]
    async fn buffered_prefix_preserves_data_when_the_socket_blocks() {
        verify_fragmented_client_data(Some(512)).await;
    }

    async fn verify_fragmented_client_data(contiguous: Option<u16>) {
        let (client_io, server_io) = tokio::io::duplex(96);
        let (mut client, connection) = h2::client::Builder::new()
            .contiguous_default_data(contiguous).handshake(client_io).await.unwrap();''')

change("h2/src/codec/framed_write.rs", framed_write)
change("h2/src/codec/mod.rs", codec)
change("h2/src/client.rs", client)
change("src/direct.rs", direct)
Path(sys.argv[2]).write_text("".join(patch))

