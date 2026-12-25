import sys,difflib
from pathlib import Path
tree,out=map(Path,sys.argv[1:])
p=tree/'src/front.rs'
src=p.read_text(encoding="utf-8")
s=src
def sub(k,v,n=1):
 global s
 assert s.count(k)==n,(k,s.count(k))
 s=s.replace(k,v)
sub('async fn serve_stream(','''#[cfg(test)]
#[test]
fn headers_flush_requires_pending_body() {
    assert!(!header_flush_ready(false,true));
    assert!(!header_flush_ready(true,false));
    assert!(header_flush_ready(true,true));
}

fn header_flush_ready(enabled: bool, pending: bool) -> bool {
    enabled && pending
}

async fn serve_stream(
    flush_headers: Option<Arc<AtomicBool>>,''')
sub('async fn write_response(','''async fn write_response(
    flush_headers: Option<&AtomicBool>,''')
sub('response, sender, flush_after_data.as_deref(), response_activity, terminal_wait','flush_headers.as_deref(), response, sender, flush_after_data.as_deref(), response_activity, terminal_wait',2)
sub('    let first = match first {','''    let pending = first.is_pending();
    let first = match first {''')
sub('    let stream = sender.send_response(response, false)?;','''    let stream = sender.send_response(response, false)?;
    // Reuse the same bounded write pass as the parent. The body future
    // remains registered, including for errors and trailing HEADERS.
    if header_flush_ready(flush_headers.is_some(), pending) {
        mark_data_queued(flush_headers);
        static REPORTED: AtomicBool = AtomicBool::new(false);
        if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
            eprintln!("armed inline GET header flush");
        }
    }''')
sub('        let stream = serve_stream(','''        static GET_HEADERS: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
            std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_GET_HEADERS").is_some_and(|v| v == "1")
        });
        let flush_headers = if inline_download && mixed_aware && *GET_HEADERS
            && request.method() == http::Method::GET && request.body().is_end_stream()
            && xhttp_suffix(&router, request.uri().path()).is_some()
        {
            flush_after_data.clone()
        } else { None };
        let stream = serve_stream(
            flush_headers,''')
p.write_text(s,encoding='utf8',newline='\n')
out.write_text(''.join(difflib.unified_diff(src.splitlines(True),s.splitlines(True),'a/src/front.rs','b/src/front.rs')),encoding='utf8',newline='\n')
