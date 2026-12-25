"""Arm the h2 receiver while consuming a DATA frame and flush before yielding."""
from difflib import unified_diff
from pathlib import Path
import sys

tree, output = map(Path, sys.argv[1:])
diff = []


def edit(file, before, after):
    path = tree / file
    old = path.read_text(encoding="utf-8")
    assert old.count(before) == 1, (file, before)
    new = old.replace(before, after, 1)
    path.write_text(new, encoding="utf-8", newline="\n")
    diff.extend(unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True),
                             f"a/{file}", f"b/{file}"))


streams = "h2/src/proto/streams/streams.rs"
edit(streams, """    pub fn poll_data_and_release(
        &mut self,
        cx: &Context,
    ) -> Poll<Option<Result<(Bytes, bool), crate::Error>>> {""",
     """    pub fn poll_data_and_release(
        &mut self,
        cx: &Context,
        arm_next: bool,
    ) -> Poll<Option<Result<(Bytes, bool, bool), crate::Error>>> {""")
edit(streams, "                Poll::Ready(Some(Ok((data.payload, end))))",
     """                let armed = arm_next && stream.pending_recv.is_empty()
                    && matches!(stream.state.ensure_recv_open(), Ok(true));
                if armed && stream.recv_task.as_ref().is_none_or(|task| !task.will_wake(cx.waker())) {
                    stream.recv_task = Some(cx.waker().clone());
                }
                Poll::Ready(Some(Ok((data.payload, end, armed))))""")

share = "h2/src/share.rs"
edit(share, """        let next = self.inner.inner.poll_data_and_release(cx);
        if self.bytes_before_window_promotion != 0 {
            if let Poll::Ready(Some(Ok((data, end)))) = &next {""",
     """        self.poll_data_releasing_and_arming(cx, false)
            .map(|next| next.map(|result| result.map(|(data, end, _)| (data, end))))
    }

    /// Poll DATA, release receive credit and optionally arm the next empty-queue wait.
    #[doc(hidden)]
    pub fn poll_data_releasing_and_arming(
        &mut self,
        cx: &mut Context<'_>,
        arm_next: bool,
    ) -> Poll<Option<Result<(Bytes, bool, bool), crate::Error>>> {
        let next = self.inner.inner.poll_data_and_release(cx, arm_next);
        if self.bytes_before_window_promotion != 0 {
            if let Poll::Ready(Some(Ok((data, end, _)))) = &next {""")

direct = "src/direct.rs"
edit(direct, """    loop {
        let next = match first.take() {
            Some(frame) => Some(frame),
            None => inbound.frame().await,
        };""",
     """    static ARM_ORIGIN_RESPONSE: LazyLock<bool> = LazyLock::new(|| {
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_ARM_ORIGIN_RESPONSE")
            .is_some_and(|mode| mode == "1")
    });
    let arm_after_data = matches!(&inbound, Body::Direct(body) if body.inline_response)
        && terminal_wait.is_none() && *ARM_ORIGIN_RESPONSE;
    loop {
        let next = match first.take() {
            Some(frame) => Some(frame),
            None if arm_after_data => {
                poll_fn(|cx| poll_inline_response(&mut inbound, &mut stream, cx, &mut on_frame_queued))
                    .await?
            }
            None => inbound.frame().await,
        };""")
edit(direct, "async fn forward_body(\n", """fn poll_inline_response(
    inbound: &mut Body,
    stream: &mut SendStream<Bytes>,
    cx: &mut Context<'_>,
    on_frame_queued: &mut impl FnMut(),
) -> Poll<Result<Option<Result<Frame<Bytes>, BoxError>>, BoxError>> {
    if let Body::Direct(body) = inbound {
        if !body.finished && !body.data_done {
            match std::task::ready!(body.source.poll_data_releasing_and_arming(cx, true)) {
                Some(Ok((mut data, end, armed))) => {
                    body.finished = end;
                    if armed && !end && !data.is_empty() && data.len() <= PACKET_FRAME_LIMIT
                        && stream.try_send_reserved(&mut data, false)?
                    {
                        // The receive waker was installed while holding the input lock.
                        // Send and yield in this same poll, without awaiting send credit.
                        static REPORTED: std::sync::Once = std::sync::Once::new();
                        REPORTED.call_once(|| eprintln!("armed the next inline XHTTP response read with DATA"));
                        on_frame_queued();
                        return Poll::Pending;
                    }
                    return Poll::Ready(Ok(Some(Ok(Frame::data(data)))));
                }
                Some(Err(error)) => return Poll::Ready(Ok(Some(Err(error.into())))),
                None => body.data_done = true,
            }
        }
    }
    Pin::new(inbound).poll_frame(cx).map(Ok)
}

async fn forward_body(
""")

edit(direct, "    finished: bool,\n", "    finished: bool,\n    inline_response: bool,\n")
edit(direct, "Self { source, upload, data_done: false, finished: false }", "Self { source, upload, data_done: false, finished: false, inline_response: false }")
edit(direct, "        self.source.signal_data(signal, active_responses, mixed_response);", """        self.inline_response = true;
        self.source.signal_data(signal, active_responses, mixed_response);""")
test = """
#[cfg(test)]
mod inline_response_arm_tests {
    use super::*;
    #[tokio::test(flavor = "current_thread")]
    async fn armed_response_wakes_for_next_data_and_stops_at_end() {
        let (client_io, server_io) = tokio::io::duplex(8192);
        let (mut client, connection) = h2::client::handshake(client_io).await.unwrap();
        let sending = tokio::spawn(connection);
        let (registered, ready) = tokio::sync::oneshot::channel();
        let serving = tokio::spawn(async move {
            let mut connection = h2::server::handshake(server_io).await.unwrap();
            let (_request, mut respond) = connection.accept().await.unwrap().unwrap();
            let mut body = respond.send_response(http::Response::new(()), false).unwrap();
            body.send_data(bytes::Bytes::from_static(b"first"), false).unwrap();
            tokio::select! {
                _ = ready => (),
                _ = connection.accept() => panic!("unexpected close"),
            }
            body.send_data(bytes::Bytes::from_static(b"second"), true).unwrap();
            let _ = connection.accept().await;
        });
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let request = http::Request::get("http://origin/transport.js/session").body(()).unwrap();
            let (response, _) = client.send_request(request, true).unwrap();
            let mut body = response.await.unwrap().into_body();
            let mut signal = Some(registered);
            std::future::poll_fn(|cx| {
                let Some(Ok((data, end, armed))) =
                    std::task::ready!(body.poll_data_releasing_and_arming(cx, true))
                else { panic!("expected DATA"); };
                if let Some(notify) = signal.take() {
                    assert_eq!(&data[..], b"first");
                    assert!(!end && armed);
                    notify.send(()).unwrap();
                    Poll::Pending
                } else {
                    assert_eq!(&data[..], b"second");
                    assert!(end && !armed);
                    Poll::Ready(())
                }
            }).await;
        }).await.unwrap();
        serving.abort();
        sending.abort();
    }
}
"""

front = (tree/"src/front.rs").read_text(encoding="utf-8")
edit("src/front.rs", front, front+test)
output.write_text("".join(diff), encoding="utf-8", newline="\n")
