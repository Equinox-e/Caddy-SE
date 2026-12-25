from difflib import unified_diff
from pathlib import Path
import sys

root, output = map(Path, sys.argv[1:3])
name = "src/front.rs"
path = root/name
original = path.read_text(encoding="utf-8")
source = original

def once(old, new):
    global source
    assert source.count(old) == 1, (old, source.count(old))
    source = source.replace(old,new,1)

once("""    let active_responses = adaptive_response.then_some(&ACTIVE_INLINE_RESPONSES);""",
     """    let active_responses = adaptive_response.then_some(&ACTIVE_INLINE_RESPONSES);
    let armed_single_write = adaptive_response
        && std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_FRONT_ARMED_SINGLE_WRITE")
            .is_some_and(|mode| mode == "1");""")

once("""                        let mut completed = false;
                        if response_ready && full_poll_armed && !write_only_last_poll && side_idle""",
     """                        let mut completed = false;
                        if armed_single_write && !response_ready && full_poll_armed
                            && !write_only_last_poll && side_idle
                            && active_responses.is_some_and(|count| count.load(Ordering::Acquire) == 1)
                            && !mixed_response.as_ref().is_some_and(|mixed| mixed.load(Ordering::Acquire))
                            && tokio::task::coop::has_budget_remaining()
                        {
                            let flushed = connection.try_poll_stream_writes_if(cx, |socket, cx| {
                                if !socket.waiting_for_socket(cx) {
                                    return false;
                                }
                                // A leased origin is driven by the current task. Its DATA
                                // hint is only available after this poll of the response.
                                completed = std::future::Future::poll(Pin::as_mut(&mut active), cx).is_ready();
                                !completed && flush_after_data.as_ref()
                                    .is_some_and(|flag| flag.swap(false, Ordering::Relaxed))
                            });
                            match flushed {
                                Ok(true) => {
                                    write_only_last_poll = true;
                                    static REPORTED: std::sync::Once = std::sync::Once::new();
                                    if !REPORTED.is_completed() {
                                        REPORTED.call_once(|| {
                                            eprintln!("flushed one XHTTP response while the front reader was armed");
                                        });
                                    }
                                    return Poll::Pending;
                                }
                                Ok(false) => {}
                                Err(error) => return Poll::Ready((false, false, false, Some(Some(Err(error))))),
                            }
                        }
                        if response_ready && full_poll_armed && !write_only_last_poll && side_idle""")

path.write_text(source, encoding="utf-8", newline="\n")
output.write_text("".join(unified_diff(original.splitlines(keepends=True), source.splitlines(keepends=True),
                                         f"a/{name}", f"b/{name}")), encoding="utf-8", newline="\n")

