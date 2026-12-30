"""Move short-lived branch state out of durable HTTP/2 stream tasks."""
import hashlib
from pathlib import Path
import textwrap

def specialize(source,kit):
 assert __debug__
 def read(name,digest):
  path=source/'src'/name
  assert path.is_file()and not path.is_symlink()and hashlib.sha256(path.read_bytes()).hexdigest()==digest
  return path,path.read_text(encoding='utf-8')
 def once(body,old,new,n=1):
  assert body.count(old)==n,(body.count(old),n)
  return body.replace(old,new)
 lib,l=read('lib.rs','50d9a535ad5dc6c4415e03c67cb9661be58ee174696da87e3554cb2a500d53b0')
 direct,d=read('direct.rs','a77e2624fcbfcc22fc5d9077577cda0d2923132880916eb1f748d15495a6b4d9')
 front,f=read('front.rs','d8674bb799db452a8d4c06ff3394f42988d3cea4a00ab1b760e148a5a261e3a0')
 # The diagnostic closure borrowed a future before .await under cfg(test)
 # and changed its layout. The type-only guard measures the real path.
 a=f.index('    #[cfg(test)] {\n        static REPORT:')
 b=f.index('    let Ok(mut response) = relay.await;',a)
 assert 'META_RELAY future_bytes=' in f[a:b] and b-a<300
 f=f[:a]+f[b:]
 f=once(f,'    let relay = relay_request(&router, request, deferred);','''    // Only the header phase holds this state. Drop it before awaiting
    // either streaming half so delayed bodies cannot retain it.
    let relay = Box::pin(relay_request(&router, request, deferred));''')
 f=once(f,'let mut download = std::pin::pin!(write_response(', 'let mut download = Box::pin(write_response(')
 f=once(f,'let _ = write_response(flush_headers.as_deref(), response, sender, flush_after_data.as_deref(), response_activity, terminal_wait).await;', 'let _ = Box::pin(write_response(flush_headers.as_deref(), response, sender, flush_after_data.as_deref(), response_activity, terminal_wait)).await;')
 # Unit-only regression tests. No counters in the release build.
 d+='\n'+(kit/'compact_tasks.rs').read_text('utf-8').strip('\n')+'\n'
 f+='\n'+(kit/'footprint_guard.rs').read_text('utf-8').strip('\n')+'\n'
 for path,body in ((direct,d),(front,f),(lib,l)):
  path.write_bytes(body.encode())
  print(path.name,hashlib.sha256(path.read_bytes()).hexdigest())
if __name__=='__main__':specialize(Path.cwd(),Path(__file__).resolve().parent)
