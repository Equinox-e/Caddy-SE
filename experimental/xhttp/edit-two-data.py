from pathlib import Path
import sys,difflib
root,out=map(Path,sys.argv[1:])
diff=[]
def load(name):
 global path,old,s
 path=root/'src'/name
 old=s=path.read_text()
def replace(a,b):
 global s
 assert s.count(a)==1,(a,s.count(a))
 s=s.replace(a,b)
def save():
 diff.extend(difflib.unified_diff(old.splitlines(True),s.splitlines(True),'a/src/'+path.name,'b/src/'+path.name))
 path.write_text(s)
load('main.rs')
replace('        .is_some_and(|length| (1..=direct::PACKET_FRAME_LIMIT).contains(&length))','''        .is_some_and(|length| (1..=direct::PACKET_FRAME_LIMIT).contains(&length)
            || (length > direct::PACKET_FRAME_LIMIT && length <= 2 * direct::PACKET_FRAME_LIMIT
                && request.headers().get_all(header::CONTENT_LENGTH).iter().count() == 1
                && !request.headers().contains_key(header::TRAILER)
                && *TWO_PACKET_DATA))''')
s+="""
static TWO_PACKET_DATA: std::sync::LazyLock<bool> = std::sync::LazyLock::new(||
    std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_TWO_DATA").is_some_and(|v| v == "1"));

#[test]
fn bounded_numbered_post() {
    for length in [0usize, 16384, 16385, 16494, 32768, 32769] {
        let mut req = Request::post("/s/1").header(header::CONTENT_LENGTH, length.to_string()).body(()).unwrap();
        assert_eq!(packet_upload(&req, "/s/1"), length == 16384 || (*TWO_PACKET_DATA && (16385..=32768).contains(&length)));
        assert!(!packet_upload(&req, "/s"));
        assert!(!packet_upload(&req, "/s/nonseq"));
        req.headers_mut().insert(header::EXPECT, "100-continue".parse().unwrap());
        assert!(!packet_upload(&req, "/s/1"));
    }
}
"""
save()
load("direct.rs")
replace('        let packet_http1 = self.packet_http1.as_ref()', '''        let two_data = coalesce_packet && *crate::TWO_PACKET_DATA &&
            request.headers().get(http::header::CONTENT_LENGTH)
                .and_then(|v| v.to_str().ok()?.parse::<usize>().ok())
                .is_some_and(|n| n > PACKET_FRAME_LIMIT && n <= 2 * PACKET_FRAME_LIMIT);
        let packet_http1 = self.packet_http1.as_ref().filter(|_| !two_data)''')
replace('        let first_frame = if coalesce_packet {','''        let first_frame = if two_data {
            static SELECTED: std::sync::Once = std::sync::Once::new();
            SELECTED.call_once(|| eprintln!("selected two-frame XHTTP packet"));
            match poll_fn(|cx| Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))).await {
                Poll::Ready(frame) => frame.transpose()?,
                Poll::Pending => None,
            }
        } else if coalesce_packet {''')
replace('        let done = match first_frame {','''        let check_second = two_data && first_frame.is_some();
        let done = match first_frame {''')
anchor='        let driver = if deferred_upload.is_some() { driver } else { None };'
replace(anchor,'''        // A second frame is optional. Do not wait, allocate a joint buffer or discard trailers.
        let mut pending_frame = None;
        if check_second {
            match poll_fn(|cx| Poll::Ready(Pin::new(&mut inbound).poll_frame(cx))).await {
                Poll::Ready(Some(Ok(frame))) if inbound.is_end_stream()
                    && frame.data_ref().is_some_and(|data| data.len() <= PACKET_FRAME_LIMIT) => {
                    send_packet_frame(&mut stream, frame, true).await?;
                    static HIT: std::sync::Once = std::sync::Once::new();
                    HIT.call_once(|| eprintln!("queued second XHTTP packet DATA"));
                    return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
                }
                Poll::Ready(Some(item)) => pending_frame = Some(item),
                Poll::Ready(None) => {
                    stream.send_data(Bytes::new(), true)?;
                    return Ok(response.await?.map(|body| Body::Direct(Downstream::new(body, None))));
                }
                Poll::Pending => {}
            }
        }
'''+anchor)
replace('forward_body(inbound, stream, None, None, ready_upload_pair','forward_body(inbound, stream, pending_frame, None, ready_upload_pair')
save()
(out.parent/'direct-final.rs').write_text(s)
out.write_text(''.join(diff))
