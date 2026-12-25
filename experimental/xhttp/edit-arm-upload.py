"""Register the next request-body wait under the existing receive lock."""
from pathlib import Path
import sys,difflib
root,out=map(Path,sys.argv[1:])
p=root/'src/direct.rs'
old=p.read_text()
s=old
def replace(a,b):
 global s
 assert s.count(a)==1,(a,s.count(a))
 s=s.replace(a,b)
replace('fn poll_inline_response(\n','fn poll_armed_body(\n    upload: bool,\n')
replace('REPORTED.call_once(|| eprintln!("armed the next inline XHTTP response read with DATA"));','''if upload {
                            static UPLOAD: std::sync::Once = std::sync::Once::new();
                            UPLOAD.call_once(|| eprintln!("armed the next XHTTP upload read with DATA"));
                            #[cfg(test)]
                            UPLOAD_HITS.with(|n| n.set(n.get()+1));
                        } else {
                            REPORTED.call_once(|| eprintln!("armed the next inline XHTTP response read with DATA"));
                        }''')
replace('    let arm_after_data = matches!', '''    static ARM_UPLOAD: LazyLock<bool> = LazyLock::new(|| {
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_ARM_UPLOAD").is_some_and(|v| v == "1")
    });
    // ResumePending is assigned only to an eager, long XHTTP POST with an origin driver.
    // Already queued frames, insufficient credit, trailers and end-of-stream use the normal path.
    let arm_upload = ready_upload_pair == UploadPairMode::ResumePending
        && terminal_wait.is_none()
        && matches!(&inbound, Body::Direct(body) if !body.inline_response)
        && *ARM_UPLOAD;
    let arm_after_data = matches!''')
replace('None if arm_after_data => {','None if arm_after_data || arm_upload => {')
replace('poll_inline_response(&mut inbound,','poll_armed_body(arm_upload, &mut inbound,')
s+="""
#[cfg(test)]
std::thread_local! {
    static UPLOAD_HITS: std::cell::Cell<usize> = const { std::cell::Cell::new(0) };
}
#[cfg(test)]
mod upload_arm_tests {
    #[tokio::test(flavor = "current_thread")]
    async fn staged_first_frame_returns_to_armed_receiver() {
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let (a,b) = tokio::io::duplex(8192);
            let (mut client,conn) = h2::client::handshake(a).await.unwrap();
            let client_task = tokio::spawn(conn);
            let request = || http::Request::post("http://origin/transport.js/s").body(()).unwrap();
            let (_client_reply,mut tx) = client.send_request(request(),false).unwrap();
            let mut server = h2::server::handshake(b).await.unwrap();
            let (req,_respond) = server.accept().await.unwrap().unwrap();
            let server_task = tokio::spawn(async move { let _ = server.accept().await; });
            let (a,b) = tokio::io::duplex(8192);
            let (mut peer,conn) = h2::client::handshake(a).await.unwrap();
            let peer_task = tokio::spawn(conn);
            let (_peer_reply,send) = peer.send_request(request(),false).unwrap();
            let mut backend = h2::server::handshake(b).await.unwrap();
            let (req2,_reply) = backend.accept().await.unwrap().unwrap();
            let backend_task = tokio::spawn(async move { let _ = backend.accept().await; });
            let mut rx = req2.into_body();
            UPLOAD_HITS.with(|n| n.set(0));
            let mut flushes = 0;
            let forward = forward_body(Body::Direct(Downstream::new(req.into_body(),None)), send,
                Some(Ok(Frame::data(Bytes::from_static(b"first")))), None,
                UploadPairMode::ResumePending, || flushes+=1);
            let exchange = async {
                assert_eq!(&rx.data().await.unwrap().unwrap()[..], b"first");
                tx.send_data(Bytes::from_static(b"second"),false).unwrap();
                assert_eq!(&rx.data().await.unwrap().unwrap()[..], b"second");
                let mut trailers = http::HeaderMap::new();
                trailers.insert("x-check",http::HeaderValue::from_static("done"));
                tx.send_trailers(trailers).unwrap();
                assert!(rx.data().await.is_none());
                assert_eq!(rx.trailers().await.unwrap().unwrap()["x-check"], "done");
            };
            let (result,()) = tokio::join!(forward,exchange);
            result.unwrap();
            assert!(flushes>=2);
            if std::env::var("CADDY_SE_EXPERIMENT_XHTTP_ARM_UPLOAD").as_deref()==Ok("1") {
                UPLOAD_HITS.with(|n| assert_eq!(n.get(),1));
            }
            for task in [server_task,backend_task] {task.abort();}
            client_task.abort();
            peer_task.abort();
        }).await.unwrap();
    }

    use super::*;
    #[tokio::test(flavor = "current_thread")]
    async fn request_read_wakes_for_trailers_after_an_armed_data() {
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let (a,b) = tokio::io::duplex(8192);
            let (mut client,conn) = h2::client::handshake(a).await.unwrap();
            let client_task = tokio::spawn(conn);
            let req = http::Request::post("http://origin/transport.js/s").body(()).unwrap();
            let (_response,mut tx) = client.send_request(req,false).unwrap();
            tx.send_data(Bytes::from_static(b"payload"), false).unwrap();
            let mut server = h2::server::handshake(b).await.unwrap();
            let (req,_respond) = server.accept().await.unwrap().unwrap();
            let server_task = tokio::spawn(async move { let _ = server.accept().await; });
            let mut rx = req.into_body();
            let mut first = true;
            std::future::poll_fn(|cx| {
                let frame = std::task::ready!(rx.poll_data_releasing_and_arming(cx,true));
                if first {
                    let (data,end,armed) = frame.unwrap().unwrap();
                    assert_eq!(&data[..],b"payload");
                    assert!(!end && armed);
                    let mut trailers = http::HeaderMap::new();
                    trailers.insert("x-check",http::HeaderValue::from_static("ok"));
                    tx.send_trailers(trailers).unwrap();
                    first = false;
                    Poll::Pending
                } else {
                    assert!(frame.is_none());
                    Poll::Ready(())
                }
            }).await;
            assert_eq!(rx.trailers().await.unwrap().unwrap()["x-check"], "ok");
            server_task.abort();
            client_task.abort();
        }).await.unwrap();
    }
}
"""
replace("let next = if ready_upload_pair == UploadPairMode::ResumePending {", """// When the first DATA needed the slow path, do not park here forever.
                        // A pending lookahead must return control to the armed receiver.
                        if arm_upload {
                            static FALLBACK: std::sync::Once = std::sync::Once::new();
                            FALLBACK.call_once(|| eprintln!("upload path fallback"));
                        }
                        let next = if ready_upload_pair == UploadPairMode::ResumePending && !arm_upload {""")
replace("    let arm_after_data = matches!", """    if arm_upload {
        static SELECTED: std::sync::Once = std::sync::Once::new();
        SELECTED.call_once(|| eprintln!("upload path selected"));
    }
    let arm_after_data = matches!""")
replace("None if arm_after_data || arm_upload => {", """None if arm_after_data || arm_upload => {
                if arm_upload {
                    static RESUMED: std::sync::Once = std::sync::Once::new();
                    RESUMED.call_once(|| eprintln!("upload path resumed"));
                }""")
p.write_text(s)
(out.parent/'direct-final.rs').write_text(s)
out.write_text(''.join(difflib.unified_diff(old.splitlines(True),s.splitlines(True),'a/src/direct.rs','b/src/direct.rs')))
