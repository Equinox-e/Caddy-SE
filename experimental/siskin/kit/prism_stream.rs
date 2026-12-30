//! Optional byte-stream adaptation for one explicitly named Xray /Tun service.
//! Message boundaries are part of normal gRPC semantics. This module must never
//! be enabled for an arbitrary gRPC backend or for multi-hunk / datagram traffic.
//! No application bytes are inspected: only the gRPC prefix and one protobuf key
//! and length. No timers and no waiting to fill a batch.
use super::{Body, BoxError};
use bytes::Bytes;
use http::{HeaderMap, Method, Request, Response, Version, header};
use http_body::{Body as HttpBody, Frame};
use std::future::poll_fn;
use std::pin::Pin;
use std::sync::{Arc, LazyLock, Once};
use std::sync::atomic::{AtomicBool, Ordering};
use std::task::Poll;

const LIMIT: usize = 49152;
const MIN: usize = 1024;
const MAX: usize = 16384;
const HEADER: usize = 5;

fn proto(headers: &HeaderMap) -> bool {
    let mut enc = headers.get_all("grpc-encoding").iter();
    if let Some(h) = enc.next() {
        if h != "identity" || enc.next().is_some() { return false; }
    }
    let mut types = headers.get_all(header::CONTENT_TYPE).iter();
    matches!(types.next().map(|h|h.as_bytes()),Some(b"application/grpc" | b"application/grpc+proto"))
        && types.next().is_none()
        && ![header::CONTENT_LENGTH, header::CONTENT_ENCODING, header::TRANSFER_ENCODING, header::UPGRADE,
            header::RANGE, header::CONTENT_RANGE].iter().any(|k| headers.contains_key(k))
        && !["content-digest","digest","content-md5","signature","signature-input","grpc-message-type",
             "grpc-status","grpc-previous-rpc-attempts","grpc-internal-encoding-request"].iter()
            .any(|k|headers.contains_key(*k))
}

fn allowed<T>(req: &Request<T>, service: &str) -> bool {
    !service.is_empty() && service.len()<=96
        && service.bytes().all(|c|c.is_ascii_alphanumeric() || matches!(c,b'.'|b'_'|b'-'))
        && req.method()==Method::POST && req.version()==Version::HTTP_2
        && req.uri().query().is_none()
        && req.uri().path().strip_prefix('/').and_then(|s|s.strip_suffix("/Tun"))==Some(service)
        && proto(req.headers())
}

pub(super) fn select<T>(req: &Request<T>) -> Option<Box<Reader>> {
    // All variables must be present. The switch is never inferred from live data.
    static MODE: LazyLock<Option<(String, u8)>> = LazyLock::new(|| {
        let n=match std::env::var("CADDY_SE_EXPERIMENT_XRAY_TUN").as_deref(){
            Ok("1") => 1, Ok("2")=>2, Ok("3")=>3, Ok("4")=>4, Ok("5")=>5, _=>return None,
        };
        let service=std::env::var("CADDY_SE_EXPERIMENT_XRAY_SERVICE").ok()?;
        Some((service,n))
    });
    let (service,n)=MODE.as_ref()?;
    static COUNT:LazyLock<bool>=LazyLock::new(||std::env::var("CADDY_SE_EXPERIMENT_XRAY_COUNTS").is_ok_and(|v|v=="1"));
    allowed(req,service).then(||{
        let mut r=Box::new(Reader::new(*n));
        if *COUNT {r.tally=Some(Box::default());}
        r
    })
}

#[derive(Clone,Copy)]
struct Part { begin: usize, payload: usize, end: usize }

// Up to four already-ready HTTP/2 frames. The original shared buffers
// remain alive until we have validated every rewrite in the batch.
// Construct a single final Bytes object without a staging payload copy.
struct Pieces {
    frames:[Bytes;4],
    count:usize,
    total:usize,
}

impl Pieces {
    fn new(first:Bytes)->Self {
        let total=first.len();
        Self{frames:[first,Bytes::new(),Bytes::new(),Bytes::new()],count:1,total}
    }
    fn len(&self)->usize { self.total }
    fn push(&mut self, data:Bytes) {
        debug_assert!(self.count<4 && !data.is_empty() && self.total+data.len()<=LIMIT);
        self.total+=data.len();
        self.frames[self.count]=data;
        self.count+=1;
    }
    fn octet(&self,mut pos:usize)->Option<u8>{
        for b in &self.frames[..self.count] {
            if pos<b.len(){return b.get(pos).copied()}
            pos-=b.len();
        }
        None
    }
    fn span(&self,mut start:usize, end:usize,mut take:impl FnMut(&[u8])){
        debug_assert!(start<=end && end<=self.total);
        let mut left=end-start;
        if left==0 {return}
        for b in &self.frames[..self.count] {
            if start>=b.len() {start-=b.len();continue}
            let n=left.min(b.len()-start);
            take(&b[start..start+n]);
            left-=n;
            if left==0{return}
            start=0;
        }
        debug_assert_eq!(left,0);
    }
    fn write_to(&self,out:&mut Vec<u8>,start:usize,end:usize) {
        self.span(start,end,|b|out.extend_from_slice(b));
    }
    fn original(mut self)->Bytes {
        if self.count==1 {return std::mem::take(&mut self.frames[0])}
        let mut out=Vec::with_capacity(self.total);
        self.write_to(&mut out,0,self.total);
        Bytes::from(out)
    }
}

fn only_field(data:&Pieces, begin:usize, end:usize)->Option<usize>{
    if end<=begin+1 || data.octet(begin)!=Some(10) { return None; }
    let mut n=0usize;
    for i in 0..3 {
        if begin+1+i>=end { return None; }
        let b=data.octet(begin+1+i)?;
        n|=usize::from(b&127)<<(7*i);
        if b&128==0 {
            if (i!=0 && b==0) || end-begin!=2+i+n {return None;}
            return Some(2+i);
        }
    }
    None
}

fn combine(out:&mut Vec<u8>,data:&Pieces,a:Part,b:Part) {
    let len = (a.end-a.payload)+(b.end-b.payload);
    let varbytes=if len<128 {1} else if len<16384 {2} else {3};
    out.push(0);
    out.extend_from_slice(&((1+varbytes+len)as u32).to_be_bytes());
    out.push(10);
    let mut x=len;
    while x>=128 {out.push((x as u8)|128);x>>=7;}
    out.push(x as u8);
    data.write_to(out,a.payload,a.end);
    data.write_to(out,b.payload,b.end);
}

// Opt-in diagnostics of the synthetic traffic only. Publish counters in
// groups of four completed RPCs. No request IDs, addresses or payloads.
#[derive(Default)]
struct Tally([u64;16]);

impl Drop for Tally {
    fn drop(&mut self){
        static SUM:std::sync::Mutex<[u64;16]>=std::sync::Mutex::new([0;16]);
        if let Ok(mut total)=SUM.lock() {
            self.0[0]=1;
            for (p,n) in total.iter_mut().zip(self.0.iter()) { *p=p.saturating_add(*n); }
            if total[0]%4==0 {
                eprintln!("SE Tun counts {} {} {} {} {} {} {} {} {} {} {} {} {} {} {} {}",
                    total[0],total[1],total[2],total[3],total[4],total[5],total[6],total[7],
                    total[8],total[9],total[10],total[11],total[12],total[13],total[14],total[15]);
            }
        }
    }
}

pub(super) struct Reader {
    tally: Option<Box<Tally>>,
    gate: Arc<AtomicBool>,
    mode: u8,
    first: bool,
    disabled: bool,
    header: [u8;HEADER],
    need: usize,
    left: usize,
    #[cfg(test)] pairs: usize,
}

impl Reader {
    fn new(mode:u8)->Self {
        Self{tally:None,gate:Arc::new(AtomicBool::new(false)),mode,first:true,disabled:false,
            header:[0;HEADER],need:HEADER,left:0,
            #[cfg(test)] pairs:0}
    }
    pub(super) fn permit(&self)->Arc<AtomicBool>{self.gate.clone()}
    pub(super) fn accept<T>(permit:&AtomicBool,response:&Response<T>){
        if response.status()==200 && proto(response.headers()) {
            permit.store(true,Ordering::Release);
        }
    }
    // Never carry payload from one wakeup into another. Skip continuation
    // fragments in place, including a split five-byte header. Disable on
    // compressed, unfamiliar or oversized records. Delimiter state is
    // always calculated from the original wire stream.
    fn rewrite(&mut self, data:Bytes, allow:bool)->Bytes {
        self.transform(Pieces::new(data),allow)
    }
    fn transform(&mut self,data:Pieces, allow:bool)->Bytes{
        if self.disabled {return data.original()}
        if let Some(t)=&mut self.tally {
            t.0[1]+=1;
            t.0[2]+=data.count as u64;
            t.0[3]+=data.len() as u64;
        }
        // Mode 4 is a negative control: identical lookahead but original
        // message boundaries on the wire, for attribution of any savings.
        if self.mode==4 {
            if data.count>1 {
                static READY:Once=Once::new();
                READY.call_once(||eprintln!("SE Tun ready frames without message changes"));
            }
            return data.original();
        }
        let mut i=0;
        let mut prev:Option<Part>=None;
        let mut out=Vec::new();
        let mut emitted=0;
        let mut pairs=0usize;
        while i<data.len() {
            if self.left>0 {
                let take=self.left.min(data.len()-i);
                self.left-=take;
                i+=take;
                continue;
            }
            let begin=i;
            let split=self.need<HEADER;
            let n=self.need.min(data.len()-i);
            let start=HEADER-self.need;
            let mut at=start;
            data.span(i,i+n,|chunk|{
                self.header[at..at+chunk.len()].copy_from_slice(chunk);
                at+=chunk.len();
            });
            self.need-=n;
            i+=n;
            if self.need!=0 {break}
            self.need=HEADER;
            let size=u32::from_be_bytes(self.header[1..].try_into().unwrap())as usize;
            if self.header[0]!=0 || size>4*1024*1024 {
                self.disabled=true;
                return data.original();
            }
            let initial=std::mem::replace(&mut self.first,false);
            if let Some(t)=&mut self.tally {
                t.0[4]+=1;
                if initial {t.0[5]+=1}
                else if !allow {t.0[6]+=1}
                else if split {t.0[7]+=1}
                else if size>data.len()-i {t.0[8]+=1}
                else if size==0 {t.0[9]+=1}
                else {t.0[10]+=1}
            }
            if size>data.len()-i || split || initial || !allow || size==0 {
                self.left=size;
                prev=None;
                continue;
            }
            let end=i+size;
            let Some(payload)=only_field(&data,i,end)else{
                self.disabled=true;
                return data.original();
            };
            let current=Part{begin,payload:i+payload,end};
            i=end;
            if !(MIN..=MAX).contains(&(end-current.payload)) {
                prev=None;
                continue;
            }
            if let Some(t)=&mut self.tally {
                t.0[11]+=1;
                if end-current.payload==8192 {t.0[12]+=1;}
            }
            if let Some(old)=prev.take() {
                debug_assert_eq!(old.end,begin);
                if out.is_empty() {out.reserve(data.len());}
                data.write_to(&mut out,emitted,old.begin);
                combine(&mut out,&data,old,current);
                emitted=end;
                pairs+=1;
                if let Some(t)=&mut self.tally {
                    t.0[13]+=1;
                    t.0[14]+=(old.end-old.payload+current.end-current.payload) as u64;
                }
            }else{prev=Some(current);}
        }
        if pairs==0 {return data.original()}
        data.write_to(&mut out,emitted,data.len());
        debug_assert!(out.len()<data.len());
        #[cfg(test)] {self.pairs+=pairs;}
        static FIRST:Once=Once::new();
        FIRST.call_once(||eprintln!("SE opt-in Xray Tun combined adjacent canonical records"));
        Bytes::from(out)
    }

    pub(super) async fn ready(
        &mut self, inbound:&mut Body, data:Bytes, end:&mut bool,
        deferred:&mut Option<Result<Frame<Bytes>,BoxError>>,
    )->Bytes{
        if self.disabled { return data }
        let allow=self.gate.load(Ordering::Acquire);
        if !allow || *end || data.is_empty() || data.len()>LIMIT || self.mode==1 {
            let on=allow && data.len()<=LIMIT;
            return self.rewrite(data,on);
        }
        // Separate framing pieces often occupy distinct HTTP/2 DATA frames.
        // Look only at the immediately ready portion of this stream. Limit
        // both total copied input and number of successful poll_frame calls.
        let mut joined=Pieces::new(data);
        let extra=if self.mode==2 {1} else {3};
        let mut yielded=false;
        for _ in 0..extra {
            let mut next=poll_fn(|cx|Poll::Ready(Pin::new(&mut *inbound).poll_frame(cx))).await;
            // In mode 5 permit one cooperative turn, without a timer, for
            // an upload that already has a large fragment. Never poll for
            // additional data after this single turn returns Pending.
            if self.mode==5 && !yielded && next.is_pending()
                && (7168..=16384).contains(&joined.len()) {
                yielded=true;
                if let Some(t)=&mut self.tally {t.0[15]+=1;}
                tokio::task::yield_now().await;
                next=poll_fn(|cx|Poll::Ready(Pin::new(&mut *inbound).poll_frame(cx))).await;
            }
            let item=match next {
                Poll::Pending=>break,
                Poll::Ready(None)=>{*end=true;break;}
                Poll::Ready(Some(item))=>item,
            };
            let len=joined.len();
            if matches!(&item,Ok(frame) if frame.data_ref().is_some_and(|d| !d.is_empty() && d.len()<=LIMIT-len)){
                let bytes=item.unwrap().into_data().unwrap();
                joined.push(bytes);
                *end=inbound.is_end_stream();
                if *end || joined.len()==LIMIT {break}
                continue;
            }
            *deferred=Some(item);
            *end=false;
            break;
        }
        self.transform(joined,true)
    }
}
