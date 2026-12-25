from pathlib import Path
from difflib import unified_diff
import sys
tree,out=map(Path,sys.argv[1:])
diff=[]
def edit(name,a,b):
 p=tree/name
 s=p.read_text()
 assert s.count(a)==1,(name,a,s.count(a))
 t=s.replace(a,b)
 p.write_text(t,newline='\n')
 diff.extend(unified_diff(s.splitlines(True),t.splitlines(True),'a/'+name,'b/'+name))
d='src/direct.rs'
edit(d,'struct InlineLeaseState {','struct InlineLeaseState {\n    deferred: bool,')
edit(d,'InlineLeaseState { generation, waker: None }','InlineLeaseState { generation, waker: None, deferred: false }')
edit(d,'''impl InlineOriginLease {
    pub(crate) fn poll(&mut self, cx: &mut Context<'_>) -> Poll<()> {''','''impl InlineOriginLease {
    #[cfg(test)]
    pub(crate) fn poll(&mut self, cx: &mut Context<'_>) -> Poll<()> {
        self.poll_exchange(cx, None)
    }

    // Some(false) begins a pass, Some(true) completes its deferred write.
    pub(crate) fn poll_exchange(&mut self, cx: &mut Context<'_>, mut phase: Option<&mut bool>) -> Poll<()> {''')
edit(d,'''        let try_write_only = *LEASE_WRITE_ONLY && same_reader && !self.needs_full_poll
            && tokio::task::coop::has_budget_remaining();
        let write_poll = try_write_only.then(|| io.try_poll_stream_writes(cx, |socket, cx| {
            socket.poll_read_ready(cx).is_pending()
        }));''','''        static MERGE: LazyLock<bool> = LazyLock::new(|| {
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_MERGE_LEASE_WRITE").is_some_and(|v| v == "1")
        });
        let finishing = phase.as_deref() == Some(&true);
        if finishing && !active.deferred && same_reader {
            // drive_ready already polled the origin with this lease's waker.
            self.needs_full_poll = true;
            static REPORTED: std::sync::Once = std::sync::Once::new();
            REPORTED.call_once(|| eprintln!("merged a leased write poll with a queued XHTTP upload"));
            return Poll::Pending;
        }
        active.deferred = false;
        let try_write_only = *LEASE_WRITE_ONLY && same_reader && !self.needs_full_poll
            && tokio::task::coop::has_budget_remaining();
        let write_poll = try_write_only.then(|| io.try_poll_stream_writes(cx, |socket, cx| {
            if socket.poll_read_ready(cx).is_ready() { return false; }
            if let Some(hint) = phase.as_deref_mut().filter(|_| !finishing && *MERGE) {
                *hint = true;
                active.deferred = true;
                return false;
            }
            true
        }));
        if active.deferred {
            // The caller must complete this pass before yielding to the runtime.
            return Poll::Pending;
        }''')
edit(d,'''            if lease.is_some() {
                if let Some(background) = waker {
                    background.wake_by_ref();
                }
            }
        }
''','''            if lease.is_some() {
                if let Some(background) = waker {
                    background.wake_by_ref();
                }
            }
        } else if let Some(active) = lease.as_mut() {
            active.deferred = false;
        }
''')
edit('src/front.rs','''            if upstream.as_mut().is_some_and(|driver| driver.poll(cx).is_ready()) {
                upstream = None;
            }
            exchange.as_mut().poll(cx)''','''            let mut deferred = false;
            if upstream.as_mut().is_some_and(|driver| driver.poll_exchange(cx, Some(&mut deferred)).is_ready()) {
                upstream = None;
            }
            let result = exchange.as_mut().poll(cx);
            if deferred && upstream.as_mut().is_some_and(|driver| driver.poll_exchange(cx, Some(&mut deferred)).is_ready()) {
                upstream = None;
                if result.is_pending() { return exchange.as_mut().poll(cx); }
            }
            result''')
edit(d,'''            first_send.send_data(Bytes::from_static(b"first"), false).unwrap();''','''            if std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_MERGE_LEASE_WRITE").is_some_and(|v| v == "1") {
                let mut idle_verified = false;
                poll_fn(|cx| {
                    let mut deferred = false;
                    assert!(lease.poll_exchange(cx, Some(&mut deferred)).is_pending());
                    if !deferred {
                        cx.waker().wake_by_ref();
                        return Poll::Pending;
                    }
                    assert!(driver.state.lock().unwrap().lease.as_ref().unwrap().deferred);
                    if !idle_verified {
                        assert!(lease.poll_exchange(cx, Some(&mut deferred)).is_pending());
                        assert!(!driver.state.lock().unwrap().lease.as_ref().unwrap().deferred);
                        idle_verified = true;
                        cx.waker().wake_by_ref();
                        return Poll::Pending;
                    }
                    first_send.send_data(Bytes::from_static(b"first"), false).unwrap();
                    driver.drive_ready();
                    assert!(!driver.state.lock().unwrap().lease.as_ref().unwrap().deferred);
                    assert!(lease.poll_exchange(cx, Some(&mut deferred)).is_pending());
                    assert!(lease.needs_full_poll);
                    Poll::Ready(())
                }).await;
            } else {
                first_send.send_data(Bytes::from_static(b"first"), false).unwrap();
            }''')
out.write_text(''.join(diff),newline='\n')
