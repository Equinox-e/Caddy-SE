"""Opt-in hunk batching for explicitly selected Xray byte-stream uploads only."""
from pathlib import Path
import hashlib,sys
def clone(source,kit):
 assert __debug__
 p=source/'src/direct.rs'
 assert not p.is_symlink() and hashlib.sha256(p.read_bytes()).hexdigest()=='11ffd377f9c57cf358e20230a186cab14742cdf7416017db972a40363a2d184f'
 s=p.read_text()
 def one(a,b):
  nonlocal s
  assert s.count(a)==1,(a,s.count(a))
  s=s.replace(a,b)
 one('use super::{Body, BoxError, Endpoint};','#[path="tun_stream.rs"]\nmod tun_stream;\nuse super::{Body, BoxError, Endpoint};')
 needle='        let (response, mut stream) = request_sender.send_request(request, false)?;'
 one(needle,'''        let tun=if !self.eager_upload && !coalesce_packet && !long_xhttp_post
            && first_frame.is_none() && pending_frame.is_none() && !finish_empty {
                tun_stream::select(&request)
            } else {None};
        let permit=tun.as_ref().map(|t|t.permit());
'''+needle)
 one('pending_frame, None, ready_upload_pair, move || {','pending_frame, None, ready_upload_pair, tun, move || {')
 one('                let response = result?;\n                let upload = if let Some(deferred)', '''                let response = result?;
                if let Some(key)=permit.as_ref().filter(|_|!response.body().is_end_stream()){
                    tun_stream::Reader::accept(key,&response);
                }
                let upload = if let Some(deferred)''')
 one('first, terminal_wait, UploadPairMode::Disabled, on_frame_queued).await','first, terminal_wait, UploadPairMode::Disabled, None, on_frame_queued).await')
 one('                UploadPairMode::ResumePending, || flushes+=1);','                UploadPairMode::ResumePending, None, || flushes+=1);')
 one('    ready_upload_pair: UploadPairMode,\n    mut on_frame_queued: impl FnMut(),','    ready_upload_pair: UploadPairMode,\n    mut tun: Option<Box<tun_stream::Reader>>,\n    mut on_frame_queued: impl FnMut(),')
 one('                let should_drive = !data.is_empty() && data.len() <= PACKET_FRAME_LIMIT;', '''                let data=if let Some(view)=tun.as_mut() {
                    debug_assert!(first.is_none() && terminal_wait.is_none()
                        && ready_upload_pair==UploadPairMode::Disabled);
                    view.ready(&mut inbound,data,&mut end,&mut first).await
                } else {data};
                let should_drive = !data.is_empty() && (tun.is_some() || data.len() <= PACKET_FRAME_LIMIT);''')
 out=source/'src/tun_stream.rs'
 assert not out.exists() and not out.is_symlink()
 src='\n'.join((kit/n).read_text('utf8').strip('\n')for n in ('prism_stream.rs','prism_tests.rs'))+'\n'
 with out.open('xb') as f:f.write(src.encode())
 p.write_bytes(s.encode())
 for path in (p,out):print(path.name,hashlib.sha256(path.read_bytes()).hexdigest())
if __name__=="__main__":
 clone(Path.cwd(),Path(sys.argv[1]).resolve() if len(sys.argv)>1 else Path(__file__).resolve().parent)
