"""Keep an origin lease when a coalesced request shares the registered task."""
from difflib import unified_diff
from pathlib import Path
import sys

tree, output = map(Path, sys.argv[1:])
path = tree / "src/direct.rs"
original = path.read_text(encoding="utf-8")

def once(text, key, value):
    assert text.count(key) == 1, (key, text.count(key))
    return text.replace(key, value, 1)

source = once(original, """            driver.resume_background();
        }
        (self.sender, self.driver)
    }
}""", """            driver.resume_background(None);
        }
        (self.sender, self.driver)
    }

    async fn into_same_task_request_parts(self) -> (SendRequest<Bytes>, Option<Arc<UpstreamDriver>>) {
        if let Some(driver) = &self.driver {
            poll_fn(|cx| {
                driver.resume_background(Some(cx.waker()));
                Poll::Ready(())
            }).await;
        }
        (self.sender, self.driver)
    }
}""")

source = once(source, """    fn resume_background(&self) {
        if !self.inline_origin {
            return;
        }
        let mut state = self.state.lock().unwrap();
        if state.lease.take().is_some() {""", """    fn resume_background(&self, current: Option<&Waker>) {
        if !self.inline_origin {
            return;
        }
        let mut state = self.state.lock().unwrap();
        if current.is_some_and(|current| {
            state.lease.as_ref().and_then(|lease| lease.waker.as_ref())
                .is_some_and(|owner| owner.will_wake(current))
        }) {
            drop(state);
            static REPORTED: std::sync::Once = std::sync::Once::new();
            REPORTED.call_once(|| eprintln!("retained the XHTTP origin lease for its registered task"));
            return;
        }
        if state.lease.take().is_some() {
            static REVOKED: std::sync::Once = std::sync::Once::new();
            REVOKED.call_once(|| eprintln!("returned the XHTTP origin lease to the background driver"));""")

source = once(source, """        let packet_http1 = self.packet_http1.as_ref()
            .filter(|_| request.extensions().get::<UseH2ForPacket>().is_none());""", """        static SHARED_ORIGIN_LEASE: LazyLock<bool> = LazyLock::new(|| {
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_SHARED_ORIGIN_LEASE")
                .is_some_and(|mode| mode == "1")
        });
        let preserve_same_task_lease = *SHARED_ORIGIN_LEASE && self.inline_origin;
        let packet_http1 = self.packet_http1.as_ref()
            .filter(|_| request.extensions().get::<UseH2ForPacket>().is_none());""")
source = once(source, """                    let (mut sender, _) = peer.into_request_parts();
                    let response = sender.send_complete_request(request, Some(data))?;""", """                    let (mut sender, _) = if preserve_same_task_lease {
                        peer.into_same_task_request_parts().await
                    } else {
                        peer.into_request_parts()
                    };
                    let response = sender.send_complete_request(request, Some(data))?;""")
source = once(source, """        let (mut request_sender, driver) = peer.into_request_parts();
        if first_frame.is_none() && inbound.is_end_stream() {""", """        let headers_only = first_frame.is_none() && inbound.is_end_stream();
        let (mut request_sender, driver) = if preserve_same_task_lease && headers_only && request.method() == http::Method::GET {
            peer.into_same_task_request_parts().await
        } else {
            peer.into_request_parts()
        };
        if headers_only {""")

source = once(source, """            let peer = Peer { sender: sender.ready().await.unwrap(), driver: Some(driver.clone()) };
            let (mut sender, returned_driver) = peer.into_request_parts();""", """            let same_task_peer = Peer { sender: sender.clone().ready().await.unwrap(), driver: Some(driver.clone()) };
            let (mut packet_sender, _) = same_task_peer.into_same_task_request_parts().await;
            assert!(driver.state.lock().unwrap().lease.is_some());
            let packet = packet_sender.send_complete_request(request(), Some(Bytes::from_static(b"packet"))).unwrap();
            let mut packet = std::pin::pin!(packet);
            let mut packet_body = poll_fn(|cx| {
                assert!(lease.poll(cx).is_pending());
                packet.as_mut().poll(cx)
            }).await.unwrap().into_body();
            {
                let mut data = std::pin::pin!(packet_body.data());
                let item = poll_fn(|cx| {
                    assert!(lease.poll(cx).is_pending());
                    data.as_mut().poll(cx)
                }).await.unwrap().unwrap();
                assert_eq!(&item[..], b"packet");
            }
            assert!(packet_body.data().await.is_none());

            let peer = Peer { sender: sender.ready().await.unwrap(), driver: Some(driver.clone()) };
            let (mut sender, returned_driver) = peer.into_request_parts();""")

path.write_text(source, encoding="utf-8", newline="\n")
patch = "".join(unified_diff(original.splitlines(keepends=True), source.splitlines(keepends=True),
                             "a/src/direct.rs", "b/src/direct.rs"))
output.write_text(patch, encoding="utf-8", newline="\n")