import sys,difflib
from pathlib import Path
tree,out=map(Path,sys.argv[1:])
diff=[]
def change(f,old,new):
 p=tree/'src'/f
 src=p.read_text(encoding="utf-8")
 assert src.count(old)==1
 dst=src.replace(old,new)
 p.write_text(dst,encoding='utf8',newline='\n')
 diff.extend(difflib.unified_diff(src.splitlines(True),dst.splitlines(True),'a/src/'+f,'b/src/'+f))
change('front.rs','pub(crate) struct UseH2ForPacket;',"""pub(crate) struct UseH2ForPacket;

fn allow_first_get(enabled: bool, side_idle: bool, finished: bool, owed: bool) -> bool {
    enabled && side_idle && !finished && !owed
}

#[cfg(test)]
#[test]
fn parent_gets_a_turn_after_one_early_get() {
    let mut owed = false;
    for wanted in [true,false,true,false] {
        let start = allow_first_get(true,true,false,std::mem::take(&mut owed));
        assert_eq!(start,wanted);
        owed = start;
    }
    assert!(!allow_first_get(false,true,false,false));
    assert!(!allow_first_get(true,false,false,false));
    assert!(!allow_first_get(true,true,true,false));
}""")
change('front.rs','    let mut full_poll_armed = false;',"""    let mut full_poll_armed = false;
    let first_get = mixed_aware && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_GET_FIRST")
        .is_some_and(|v| v == "1");
    let mut owed_upload_poll = false;""")
change('front.rs','        let next = if let Some(active)', '        let mut start_get_now = false;\n        let next = if let Some(active)')
change('front.rs','                        let mut incoming = connection.poll_accept(cx);','''                        let mut incoming = connection.poll_accept(cx);
                        // Only skip one parent turn. Process exactly one newly accepted
                        // bodyless GET before a competing DATA block wakes the backend.
                        let owed = std::mem::take(&mut owed_upload_poll);
                        if allow_first_get(first_get && dedicated_download, side_idle, completed, owed)
                            && tokio::task::coop::has_budget_remaining()
                        {
                            if let Poll::Ready(Some(Ok((request, _)))) = &incoming {
                                if matches!(scheduling.inline_order(&router, request), Some(InlineOrder::StreamFirst)) {
                                    start_get_now = true;
                                    owed_upload_poll = true;
                                    full_poll_armed = false;
                                    if let Poll::Ready(next) = incoming { return Poll::Ready((false, false, false, Some(next))); }
                                }
                            }
                        }''')
change('front.rs','                slot.set(Some(stream));','''                slot.set(Some(stream));
                if start_get_now {
                    static SEEN: AtomicBool = AtomicBool::new(false);
                    if !SEEN.load(Ordering::Relaxed) && !SEEN.swap(true, Ordering::Relaxed) {
                        eprintln!("polled inline GET before parent upload");
                    }
                    let done = poll_fn(|cx| {
                        let pending = slot.as_mut().as_pin_mut().expect("installed GET");
                        Poll::Ready(std::future::Future::poll(pending, cx).is_ready())
                    }).await;
                    if done {
                        slot.set(None);
                        download_owns_idle_slot = false;
                    }
                }''')
out.write_text(''.join(diff),encoding='utf8',newline='\n')
