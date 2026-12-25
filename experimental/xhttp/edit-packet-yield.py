from difflib import unified_diff
from pathlib import Path
import sys

work=Path(sys.argv[1])
patches=[]
def change(name,edit):
    path=work/name
    old=path.read_text()
    new=edit(old)
    assert old!=new
    path.write_text(new)
    patches.extend(unified_diff(old.splitlines(keepends=True),new.splitlines(keepends=True),f"a/{name}",f"b/{name}",n=3))
def once(text,old,new):
    assert text.count(old)==1,old
    return text.replace(old,new,1)

def front(text):
    anchor="pub(crate) struct UseH2ForPacket;"
    text=once(text,anchor,anchor+'''

#[derive(Clone, Copy)]
pub(crate) struct YieldBeforeCoalescedPacket;''')
    anchor="    let write_pass = "
    text=once(text,anchor,'''    static YIELD_PACKET: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_YIELD_BEFORE_PACKET")
            .is_some_and(|mode| mode == "1")
    });
    let yield_packet = *YIELD_PACKET;
'''+anchor)
    anchor="        let inline_upload = first_free && matches!(inline, Some(InlineOrder::ConnectionFirst));"
    text=once(text,anchor,'''        if yield_packet && packet_free && matches!(inline, Some(InlineOrder::PacketFirst)) {
            request.extensions_mut().insert(YieldBeforeCoalescedPacket);
        }
'''+anchor)
    return text

def direct(text):
    anchor="use crate::front::UseH2ForPacket;"
    text=once(text,anchor,"use crate::front::{UseH2ForPacket, YieldBeforeCoalescedPacket};")
    anchor="                    let (mut sender, _) = peer.into_request_parts();\n                    let response = sender.send_complete_request(request, Some(data))?;"
    text=once(text,anchor,'''                    // The inline short request is about to make origin runnable.
                    // Give its parent connection one chance to consume long DATA first.
                    if request.extensions().get::<YieldBeforeCoalescedPacket>().is_some() && !data.is_empty() {
                        static REPORTED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
                        if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
                            eprintln!("yielded before sending one coalesced XHTTP packet");
                        }
                        tokio::task::yield_now().await;
                    }
'''+anchor)
    return text

change("src/front.rs",front)
change("src/direct.rs",direct)
Path(sys.argv[2]).write_text("".join(patches))
