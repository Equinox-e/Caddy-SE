"""Reproducible I/O edits on top of the local HTTP/2 engine. No change to TLS primitives."""
from pathlib import Path
import hashlib

def once(x,a,b):
 if x.count(a)!=1:raise ValueError((a[:80],x.count(a)))
 return x.replace(a,b)
def schedule(s):
 s=once(s,'                        let min_next = 1024u32;',r'''                        let min_next = 1024u32;
                        // This only controls the copy hint for an already admissible frame.
                        // Don't touch order, reservation, flow control or readiness.
                        static READY: std::sync::LazyLock<bool> = std::sync::LazyLock::new(||
                            std::env::var("CADDY_SE_EXPERIMENT_READY_BLOCK").as_deref()==Ok("1"));
                        let wide = *READY;''')
 s=once(s,'''                                    && current.payload().remaining() == full as usize
                                    && current.payload().inner.get_ref().remaining() == full as usize''',r'''                                    && (current.payload().remaining() == full as usize
                                        || (wide && (1024..full as usize).contains(&current.payload().remaining())))
                                    && current.payload().inner.get_ref().remaining() == current.payload().remaining()''')
 s=once(s,'                                        n @ 1..=128 => {','''                                        n @ 129..=1023 if wide => Some(n as u32),
                                        n @ 1..=128 => {''')
 return s

def codec(s):
 s=once(s,'    inspect_origin: bool,',r'''    inspect_origin: bool,
    ready_block: bool,
    // Optional counters belong to a laboratory process, never to a user or a stream.
    io_counts: bool,''')
 s=once(s,'                inspect_origin: false,',r'''                inspect_origin: false,
                ready_block: false,
                io_counts: std::env::var("CADDY_SE_EXPERIMENT_IO_REPORT").as_deref()==Ok("1"),''')
 s=once(s,'        self.encoder.contiguous_default_data = Some(ContiguousData::Front(guarded));',r'''        self.encoder.contiguous_default_data = Some(ContiguousData::Front(guarded));
        self.encoder.ready_block = guarded
            && std::env::var("CADDY_SE_EXPERIMENT_READY_BLOCK").as_deref()==Ok("1");''')
 s=once(s,'                if n == 0 {',r'''                if self.encoder.io_counts && n!=0 {
                    self.encoder.observe(16, 1);
                    self.encoder.observe(if n<=256 {17} else if n<=1024 {18} else if n<=16384 {19} else {20}, 1);
                    self.encoder.observe(21,n as u64);
                    self.encoder.observe(22,1);
                }
                if n == 0 {''')
 s=once(s,'    fn unset_frame(&mut self) -> ControlFlow {',r'''    #[cold]
    fn observe(&self, event:usize, count:u64) {
        use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
        static UP:[AtomicU64;23]=[const { AtomicU64::new(0) };23];
        static DOWN:[AtomicU64;23]=[const { AtomicU64::new(0) };23];
        let (kind,values) = match self.contiguous_default_data {
            Some(ContiguousData::Front(_))=>("down",&DOWN),
            _ if self.pack_ready_origin=>("up",&UP),
            _=>return,
        };
        let total=values[event].fetch_add(count,Relaxed)+count;
        if event==22 && total%512==0 {
            eprintln!("SE_IO {} {:?}",kind,values.each_ref().map(|n|n.load(Relaxed)));
        }
    }

    fn unset_frame(&mut self) -> ControlFlow {''')
 s=once(s,'        let prior = self.origin_tail.take();',r'''        let prior = self.origin_tail.take();
        if self.io_counts {
            let code = match &item {
                Frame::Ping(_)=>0, Frame::WindowUpdate(_)=>1, Frame::Headers(_)=>2,
                Frame::Data(v)=>match v.payload().remaining(){
                    0=>3,1..=128=>4,129..=1023=>5,1024..=8191=>6,8192..=16383=>7,16384=>8,_=>9,
                },
                _=>10,
            };
            self.observe(code,1);
        }''')
 s=once(s,'                let contiguous = len == frame::DEFAULT_MAX_FRAME_SIZE as usize',r'''                // Preserve both frame headers. This branch is only a staging hint
                // for data the existing scheduler can already send now. Never
                // collect a second partial frame on top of a large staged prefix.
                let already_ready = self.ready_block && self.queued_after_data
                    && self.buf.position()==0 && prefix<=384
                    && (1024..=frame::DEFAULT_MAX_FRAME_SIZE as usize).contains(&len)
                    && (len == frame::DEFAULT_MAX_FRAME_SIZE as usize
                        || prefix+frame::HEADER_LEN+len+self.min_buffer_capacity<=self.buf.get_ref().capacity());
                let contiguous = already_ready || len == frame::DEFAULT_MAX_FRAME_SIZE as usize''')
 s=once(s,'                if contiguous && matches!(self.contiguous_default_data, Some(ContiguousData::Front(_))) {',r'''                if self.io_counts {
                    if self.queued_after_data { self.observe(11,1); }
                    if prefix!=0 { self.observe(12,1); }
                    if contiguous { self.observe(13,1); }
                    if already_ready && (prefix!=0 || len!=frame::DEFAULT_MAX_FRAME_SIZE as usize) {
                        self.observe(14,1);
                    }
                }
                if already_ready && (prefix!=0 || len!=frame::DEFAULT_MAX_FRAME_SIZE as usize) {
                    static USED: std::sync::Once=std::sync::Once::new();
                    USED.call_once(||eprintln!("staged a guarded ready frontend block"));
                }
                if contiguous && matches!(self.contiguous_default_data, Some(ContiguousData::Front(_))) {''')
 s=once(s,'                if self.inspect_origin {','''                if self.io_counts && join.is_some() {self.observe(15,1);}
                if self.inspect_origin {''')
 return s

def front(s):
 # Reuse the stress harness with a partial writer and real h2 flow control.
 mark='    #[tokio::test(flavor = "current_thread")]\n    async fn '
 block=s[s.index(mark+'contiguous_front_data_preserves_partial_writes_and_trailers()'):s.index(mark+'short_following_data_preserves_partial_writes_and_trailers()')]
 section=block.replace('contiguous_front_data_preserves_partial_writes_and_trailers()', 'ready_subframes_preserve_partial_writes_and_trailers()')
 section=once(section,'&[0x5a; 16_384]', '&[0x5a; 5_123]')
 section=once(section,'&[0xa5; 16_384]', '&[0xa5; 513]')
 section=once(section,'observed.len(), 32_768','observed.len(), 5636').replace('16_384','5_123')
 section=once(section,'bytes.len().min(1024)','bytes.len().min(37)')
 s=once(s,block,block+section)
 # A queued header prefix, two adjacent frames' worth of DATA and trailers.
 section=once(section,'ready_subframes_preserve_partial_writes_and_trailers()', 'ready_after_headers_preserves_partial_writes_and_trailers()')
 section=once(section,'        let (headers_read, start_data) = tokio::sync::oneshot::channel();\n','')
 a=section.index('            tokio::select! {')
 section=section[:a]+section[section.index('            send.send_data(',a):]
 section=once(section,'            headers_read.send(()).unwrap();\n','').replace('5_123','16_384').replace('5636','16897')
 return once(s,block,block+section)

def secure(s):
 s=once(s,'    pub gather:bool,',r'''    pub gather:bool,
    pub can_park:bool,
    pub pending_socket:bool,''')
 s=once(s,'        if !self.ahead.is_empty() {',r'''        self.pending_socket=false;
        if !self.ahead.is_empty() {''')
 s=once(s,'        Pin::new(&mut self.socket).poll_read(cx,buf)',r'''        let result=Pin::new(&mut self.socket).poll_read(cx,buf);
        self.pending_socket=result.is_pending();
        result''')
 s=once(s,'            Self::Secure(_)=>Poll::Ready(Ok(())),',r'''            // Only the last read can establish this hint. The completion
            // of any plaintext read invalidates it, including short reads.
            Self::Secure(s) if s.get_ref().0.can_park && s.get_ref().0.pending_socket
                && s.get_ref().0.ahead.is_empty() => s.get_ref().0.socket.poll_read_ready(cx),
            Self::Secure(_)=>Poll::Ready(Ok(())),''')
 i=s.index('    fn stream(&mut self)')
 s=s[:i]+'}\n'+s[s.index('impl AsyncRead for Wire {',i):]
 s=once(s,'        self.stream().poll_read(cx,buf)',r'''        match &mut *self {
            Self::Raw(t)=>Pin::new(t).poll_read(cx,buf),
            Self::Secure(t)=>{
                t.get_mut().0.pending_socket=false;
                let result=Pin::new(t.as_mut()).poll_read(cx,buf);
                if result.is_ready() {t.get_mut().0.pending_socket=false;}
                result
            }
        }''')
 for use in ('poll_flush(cx)','poll_shutdown(cx)','poll_write(cx,buf)','poll_write_vectored(cx,buf)'):
  s=once(s,'        self.stream().'+use,'''        match &mut *self {
            Self::Raw(t)=>Pin::new(t).CALL,
            Self::Secure(t)=>Pin::new(t.as_mut()).CALL,
        }'''.replace('CALL',use))
 s=once(s,'ahead:bytes::Bytes::new(),gather};','ahead:bytes::Bytes::new(),gather,can_park:false,pending_socket:false};')
 s+=r'''
#[cfg(test)]
#[tokio::test(flavor="current_thread")]
async fn prefix_pending_starts_after_preface_and_clears_on_progress() {
    use tokio::io::{AsyncReadExt,AsyncWriteExt};
    use tokio::time::{timeout,Duration};
    timeout(Duration::from_secs(3),async{
        let l=tokio::net::TcpListener::bind(std::net::SocketAddr::from(([127,0,0,1],0))).await.unwrap();
        let socket=TcpStream::connect(l.local_addr().unwrap()).await.unwrap();
        let (mut client,_)=l.accept().await.unwrap();
        let mut s=Prefix{socket,ahead:bytes::Bytes::from_static(&[6,7]),gather:false,can_park:true,pending_socket:false};
        assert_eq!(s.read_u8().await.unwrap(),6);
        assert!(!s.pending_socket);
        assert_eq!(s.read_u8().await.unwrap(),7);
        std::future::poll_fn(|cx|{
            let mut dst=[0_u8;7];
            let mut buf=ReadBuf::new(&mut dst);
            assert!(Pin::new(&mut s).poll_read(cx,&mut buf).is_pending());
            assert!(s.pending_socket);
            Poll::Ready(())
        }).await;
        client.write_all(&[8]).await.unwrap();
        assert_eq!(s.read_u8().await.unwrap(),8);
        assert!(!s.pending_socket);
        client.shutdown().await.unwrap();
        assert_eq!(s.read(&mut [0_u8;1]).await.unwrap(),0);
        assert!(!s.pending_socket);
    }).await.unwrap()
}
'''
 return s
def library(s):
 s=once(s,'se_tls::Prefix{socket,ahead,gather:false}', 'se_tls::Prefix{socket,ahead,gather:false,can_park:false,pending_socket:false}')
 s=once(s,'                    se_tls::Wire::Secure(Box::new(s))',r'''                    s.get_mut().0.pending_socket=false;
                    s.get_mut().0.can_park=std::env::var("CADDY_SE_EXPERIMENT_READY_READ").as_deref()==Ok("1");
                    se_tls::Wire::Secure(Box::new(s))''')
 for action,name in [('insert','x-forwarded-for'),('insert','x-forwarded-proto'),('insert','x-forwarded-host'),('remove','x-real-ip'),('remove','x-forwarded-host')]:
  k='headers.'+action+'('
  s=once(s,k+'"'+name+'"',k+'HeaderName::from_static("'+name+'")')
 return s

patches={'src/lib.rs':library,'src/front.rs':front,'src/se_tls.rs':secure,'h2/src/codec/framed_write.rs':codec,'h2/src/proto/streams/prioritize.rs':schedule}
def apply(store):
 out=dict(store)
 for n,f in patches.items():
  b=store[n]
  assert hashlib.sha256(b).hexdigest()==original[n],n
  out[n]=f(b.decode('utf-8')).encode('utf-8')
 return out

original={"src/lib.rs":"50d9a535ad5dc6c4415e03c67cb9661be58ee174696da87e3554cb2a500d53b0","src/front.rs":"aedbd4e1b9a502f487667fc10a3fbb0f65b37dc2326e3c871d4aebad771d31b3","src/se_tls.rs":"74c8e6aafaa75e0af17c805fb71eabcb42cd2b68e1f72d781406a7bec631f241","h2/src/codec/framed_write.rs":"20aa055ebffaa94ae6181486a620340013a1300e64335cd40b4ba8d4ca750abf","h2/src/proto/streams/prioritize.rs":"a5b8aade0ef3558343f786c25af6f46c29077af6a6ba56447bebc7e4f885161d"}
