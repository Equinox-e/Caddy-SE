"""Use the existing contiguous writer for full frontend DATA with an empty buffer."""
from difflib import unified_diff
from pathlib import Path
import sys

tree, output = map(Path, sys.argv[1:])
diff = []

def edit(name, before, after):
    path = tree / name
    original = path.read_text(encoding="utf-8")
    assert original.count(before) == 1, (name, before, original.count(before))
    updated = original.replace(before, after, 1)
    path.write_text(updated, encoding="utf-8", newline="\n")
    diff.extend(unified_diff(original.splitlines(keepends=True), updated.splitlines(keepends=True),
                            f"a/{name}", f"b/{name}"))

writer = "h2/src/codec/framed_write.rs"
edit(writer, "    contiguous_default_data: Option<u16>,", "    contiguous_default_data: Option<ContiguousData>,")
edit(writer, "#[derive(Debug)]\nenum Next<B> {", """#[derive(Clone, Copy, Debug)]
enum ContiguousData {
    Origin(u16),
    Front,
}

#[derive(Debug)]
enum Next<B> {""")
edit(writer, "        self.encoder.contiguous_default_data = Some(max_prefix);\n    }",
     """        self.encoder.contiguous_default_data = Some(ContiguousData::Origin(max_prefix));
    }

    pub(crate) fn set_contiguous_front_data(&mut self) {
        self.encoder.contiguous_default_data = Some(ContiguousData::Front);
    }""")
edit(writer, """                    && self.contiguous_default_data.is_some_and(|max| prefix <= usize::from(max));
                if contiguous {""",
     """                    && match self.contiguous_default_data {
                        Some(ContiguousData::Origin(max)) => prefix <= usize::from(max),
                        Some(ContiguousData::Front) => prefix == 0 && self.queued_after_data,
                        None => false,
                    };
                if contiguous && matches!(self.contiguous_default_data, Some(ContiguousData::Front)) {
                    // Leave room for the following header and chained payload.
                    // Never wait for new work. Normal flush handles exhausted credit.
                    self.buf.get_mut().reserve(len + frame::HEADER_LEN + self.min_buffer_capacity);
                    static REPORTED_FRONT: std::sync::Once = std::sync::Once::new();
                    if !REPORTED_FRONT.is_completed() {
                        REPORTED_FRONT.call_once(|| eprintln!("buffered a full frontend DATA before pending output"));
                    }
                } else if contiguous {""")
codec = "h2/src/codec/mod.rs"
edit(codec, """    pub(crate) fn set_contiguous_default_data(&mut self, max_prefix: u16) {
        self.framed_write().set_contiguous_default_data(max_prefix);
    }""",
     """    pub(crate) fn set_contiguous_default_data(&mut self, max_prefix: u16) {
        self.framed_write().set_contiguous_default_data(max_prefix);
    }

    pub(crate) fn set_contiguous_front_data(&mut self) {
        self.framed_write().set_contiguous_front_data();
    }""")
connection = "h2/src/proto/connection.rs"
edit(connection, "    pub fn try_poll_stream_writes(",
     """    pub(crate) fn set_contiguous_front_data(&mut self) {
        self.codec.set_contiguous_front_data();
    }

    pub fn try_poll_stream_writes(""")
server = "h2/src/server.rs"
edit(server, "    /// Flushes queued stream writes after a full poll armed the input waker.",
     """    /// Buffer a full DATA frame when more output is pending.
    #[doc(hidden)]
    pub fn set_contiguous_front_data(&mut self) {
        self.connection.set_contiguous_front_data();
    }

    /// Flushes queued stream writes after a full poll armed the input waker.""")
front = "src/front.rs"
edit(front, """        .handshake(socket).await?;
    let upstream_shard""",
     """        .handshake(socket).await?;
    static CONTIGUOUS_FRONT_DATA: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_FRONT_QUEUED_PAIR").is_some_and(|mode| mode == "1")
    });
    if *CONTIGUOUS_FRONT_DATA {
        connection.set_contiguous_front_data();
    }
    let upstream_shard""")
test = r'''    #[tokio::test(flavor = "current_thread")]
    async fn contiguous_front_data_preserves_partial_writes_and_trailers() {
        struct PartialWriter(TcpStream);

        impl AsyncRead for PartialWriter {
            fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<'_>, buf: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_read(cx, buf)
            }
        }

        impl AsyncWrite for PartialWriter {
            fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<'_>, bytes: &[u8]) -> Poll<io::Result<usize>> {
                Pin::new(&mut self.0).poll_write(cx, &bytes[..bytes.len().min(1024)])
            }

            fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_flush(cx)
            }

            fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
                Pin::new(&mut self.0).poll_shutdown(cx)
            }
        }

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = listener.local_addr().unwrap();
        let (headers_read, start_data) = tokio::sync::oneshot::channel();
        let server = tokio::spawn(async move {
            let (socket, _) = listener.accept().await.unwrap();
            let mut connection = h2::server::handshake(PartialWriter(socket)).await.unwrap();
            connection.set_contiguous_front_data();
            let (_, mut reply) = connection.accept().await.unwrap().unwrap();
            let mut send = reply.send_response(http::Response::new(()), false).unwrap();
            tokio::select! {
                signal = start_data => signal.unwrap(),
                _ = connection.accept() => panic!("connection closed before the response headers arrived"),
            }
            send.send_data(bytes::Bytes::from_static(&[0x5a; 16_384]), false).unwrap();
            send.send_data(bytes::Bytes::from_static(&[0xa5; 16_384]), false).unwrap();
            let mut trailers = http::HeaderMap::new();
            trailers.insert("x-complete", "yes".parse().unwrap());
            send.send_trailers(trailers).unwrap();
            let _ = connection.accept().await;
        });

        timeout(Duration::from_secs(3), async {
            let socket = TcpStream::connect(address).await.unwrap();
            let (mut client, connection) = h2::client::Builder::new()
                .initial_window_size(65_535).handshake::<_, bytes::Bytes>(socket).await.unwrap();
            let driver = tokio::spawn(connection);
            let request = http::Request::builder().uri("http://localhost/").body(()).unwrap();
            let (response, _) = client.send_request(request, true).unwrap();
            let mut body = response.await.unwrap().into_body();
            headers_read.send(()).unwrap();
            let mut observed = Vec::new();
            while let Some(carry) = body.data().await {
                let carry = carry.unwrap();
                body.flow_control().release_capacity(carry.len()).unwrap();
                observed.extend_from_slice(&carry);
            }
            assert_eq!(observed.len(), 32_768);
            assert!(observed[..16_384].iter().all(|byte| *byte == 0x5a));
            assert!(observed[16_384..].iter().all(|byte| *byte == 0xa5));
            assert_eq!(body.trailers().await.unwrap().unwrap()["x-complete"], "yes");
            drop(client);
            driver.abort();
            server.await.unwrap();
        }).await.unwrap();
    }

'''
anchor = '    #[tokio::test(flavor = "current_thread")]\n    async fn replays_every_byte_after_protocol_detection() {'
edit(front, anchor, test + anchor)
edit(writer,'    contiguous_default_data: Option<ContiguousData>,','    contiguous_default_data: Option<ContiguousData>,\n    queued_after_data: bool,')
edit(writer,'                contiguous_default_data: None,','                contiguous_default_data: None,\n                queued_after_data: false,')
edit(writer,'    pub(crate) fn set_contiguous_front_data(&mut self) {',"""    pub(crate) fn mark_pending_output(&mut self, pending: bool) {
        self.encoder.queued_after_data = pending;
    }

    pub(crate) fn set_contiguous_front_data(&mut self) {""")
edit(codec,'    pub(crate) fn set_contiguous_front_data(&mut self) {',"""    pub(crate) fn mark_pending_output(&mut self, pending: bool) {
        self.framed_write().mark_pending_output(pending);
    }

    pub(crate) fn set_contiguous_front_data(&mut self) {""")
edit("h2/src/proto/streams/prioritize.rs",'                    dst.buffer(frame).expect("invalid frame");',"""                    dst.mark_pending_output(!self.pending_send.is_empty());
                    dst.buffer(frame).expect("invalid frame");
                    dst.mark_pending_output(false);""")
edit(writer,'                    let head = v.head();',"""                    if prefix == frame::DEFAULT_MAX_FRAME_SIZE as usize + frame::HEADER_LEN
                        && self.buf.position() == 0
                        && matches!(self.contiguous_default_data, Some(ContiguousData::Front))
                    {
                        static REPORTED_PAIR: std::sync::Once = std::sync::Once::new();
                        REPORTED_PAIR.call_once(|| eprintln!("chained a frontend DATA after a full DATA prefix"));
                    }
                    let head = v.head();""")
output.write_text("".join(diff), encoding="utf-8", newline="\n")
