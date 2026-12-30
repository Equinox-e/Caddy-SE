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
#[cfg(test)]
mod tests {
    use super::*;
    use super::super::{Downstream,forward_body,UploadPairMode};

    fn packet(n:usize, seed:u8)->Vec<u8>{
        let mut v=vec![0;5];
        v.push(10);
        let mut z=n;
        while z>=128 {v.push(128+(z%128)as u8);z/=128;}
        v.push(z as u8);
        for j in 0..n{v.push((j as u8).wrapping_mul(47).wrapping_add(seed));}
        let size=(v.len()-5)as u32;
        v[1..5].copy_from_slice(&size.to_be_bytes());
        v
    }

    fn unpack(mut b:&[u8])->(Vec<u8>,Vec<usize>){
        let mut out=Vec::new();
        let mut sizes=Vec::new();
        while !b.is_empty(){
            assert_eq!(b[0],0);
            let stop=5+u32::from_be_bytes(b[1..5].try_into().unwrap())as usize;
            assert!(stop<=b.len()&&b[5]==10);
            let mut j=6;
            let mut length:usize=0;
            loop {
                let tag=b[j];
                length|=((tag&127)as usize)<<(7*(j-6));
                j+=1;
                if tag&128==0 {break}
                assert!(j<11);
            }
            assert_eq!(j+length,stop);
            out.extend_from_slice(&b[j..stop]);
            sizes.push(length);
            b=&b[stop..];
        }
        (out,sizes)
    }

    #[test]
    fn discontiguous_headers_and_payloads(){
        let a=Bytes::from([packet(2,2),packet(8192,11),packet(8192,12),packet(3071,13),packet(8005,14)].concat());
        let target=unpack(&a).0;
        let mut r=Reader::new(1);
        let reference=r.rewrite(a.clone(),true);
        assert_eq!(r.pairs,2);
        // Every possible two-way split, including all varint and prefix edges.
        for n in 1..a.len(){
            let mut input=Pieces::new(a.slice(..n));
            input.push(a.slice(n..));
            let mut r=Reader::new(3);
            let out=r.transform(input,true);
            assert_eq!(r.pairs,2);
            assert_eq!(out,reference);
        }
        for n in [2,3,5,7,9,10,12,15,16,17,8207,8209,8215,16411,20009]{
            let mut input=Pieces::new(a.slice(..n-1));
            input.push(a.slice(n-1..n));
            input.push(a.slice(n..n+1));
            input.push(a.slice(n+1..));
            let mut r=Reader::new(3);
            let out=r.transform(input,true);
            assert_eq!(target,unpack(&out).0);
            assert_eq!(out,reference);
        }
    }

    #[test]
    fn original_spans_do_not_depend_on_valid_framing(){
        let mut empty=Pieces::new(Bytes::new());
        assert_eq!(empty.octet(0),None);
        empty.push(Bytes::from_static(b"ab"));
        empty.push(Bytes::from_static(b"c"));
        empty.push(Bytes::from_static(b"def"));
        let all=b"abcdef";
        for i in 0..=all.len(){
            assert_eq!(empty.octet(i),all.get(i).copied());
            for j in i..=all.len(){
                let mut out=Vec::new();
                empty.write_to(&mut out,i,j);
                assert_eq!(out,all[i..j]);
            }
        }
        assert_eq!(&empty.original()[..],all);
        let first=Bytes::from(packet(1,1));
        let bad=Bytes::from_static(&[0,0,0,0,2,10,128]);
        let b=Bytes::from([packet(8192,11),packet(8192,12)].concat());
        for i in 1..bad.len(){
            let mut p=Pieces::new(first.clone());p.push(b.clone());
            p.push(bad.slice(..i));p.push(bad.slice(i..));
            let mut r=Reader::new(3);
            let plain=r.transform(p,true);
            assert_eq!(&plain[..], &[&first[..],&b[..],&bad[..]].concat()[..]);
            assert!(r.disabled);
            assert_eq!(r.pairs,0);
        }
    }

    #[test]
    fn boundaries_unchanged_in_control(){
        let a=Bytes::from([packet(150,0),packet(8192,11),packet(8192,12),packet(3071,13),packet(8005,14)].concat());
        for split in [1,4,5,127,150,158,5000,8199,12288] {
            let mut input=Pieces::new(a.slice(..split));
            input.push(a.slice(split..));
            let mut r=Reader::new(4);
            let out=r.transform(input,true);
            assert_eq!(a,out);
            assert_eq!(r.pairs,0);
        }
        let mut r=Reader::new(3);
        r.tally=Some(Box::default());
        let out=r.rewrite(a.clone(),true);
        assert_eq!(unpack(&out).0,unpack(&a).0);
        assert_eq!(r.tally.as_ref().unwrap().0[4..14],[5,1,0,0,0,0,4,4,2,2]);
    }

    #[test]
    fn exact_route_only() {
        let q=||Request::post("https://t/grpc/Tun").version(Version::HTTP_2)
            .header("content-type","application/grpc").body(()).unwrap();
        assert!(allowed(&q(),"grpc"));
        for k in ["","grpc/","other","grpc*","grpc%2F","../grpc"]{
            assert!(!allowed(&q(),k));
        }
        for uri in ["/grpc/tun","/grpc/Tun?x=1","/grpc/TunMulti","/grpc/Tun/",
                    "/grpc//Tun","/other/Tun","/grpc/%54un"] {
            let mut m=q();*m.uri_mut()=uri.parse().unwrap();assert!(!allowed(&m,"grpc"));
        }
        for (k,v)in [("grpc-encoding","gzip"),("content-length","16110"),
                ("grpc-status","0"),("content-type","application/grpc-web"),
                ("grpc-message-type","pkg.Message"),("content-encoding","gzip"),
                ("content-digest","x"),("signature","x"),("upgrade","h2c")]{
            let mut m=q();m.headers_mut().append(k,v.parse().unwrap());
            assert!(!allowed(&m,"grpc"));
        }
        let mut h=q();*h.method_mut()=Method::GET;assert!(!allowed(&h,"grpc"));
        let mut h=q();*h.version_mut()=Version::HTTP_11;assert!(!allowed(&h,"grpc"));
        let p=Reader::new(1);
        for status in [200,403,502]{
            let r=Response::builder().status(status).body(()).unwrap();
            Reader::accept(&p.gate,&r);assert!(!p.gate.load(Ordering::Acquire));
        }
        let r=Response::builder().header("content-type","application/grpc+proto").body(()).unwrap();
        Reader::accept(&p.gate,&r);assert!(p.gate.load(Ordering::Acquire));
    }

    #[test]
    fn header_body_and_fragmented_boundaries(){
        let mut list=Vec::new();
        for (i,n) in [5,8192,8192,16,4096,12900,16384,16384,1,7,8192,1024,1024].into_iter().enumerate(){
            list.extend(packet(n,i as u8));
        }
        let all=Bytes::from(list);
        let (expected,original)=unpack(&all);
        for step in [1,2,3,4,5,7,8,17,8191,8192,8193,8200,8201,11000,16384,16400,24400,32768,49152,100000]{
            for allow in [true,false]{
                let mut pipe=Reader::new(1);
                let mut result=Vec::new();
                for i in (0..all.len()).step_by(step){
                    let chunk=all.slice(i..(i+step).min(all.len()));
                    result.extend_from_slice(&pipe.rewrite(chunk,allow));
                }
                let (data,sizes)=unpack(&result);
                assert_eq!(data,expected);
                assert_eq!(sizes[0],original[0]);
                assert_eq!(sizes.len()+pipe.pairs,original.len());
                if !allow {assert_eq!(result,&all[..]);}
                if step>all.len() && allow {assert_eq!(pipe.pairs,4);}
                assert_eq!(pipe.need,HEADER);
                assert_eq!(pipe.left,0);
                assert!(!pipe.disabled);
            }
        }
    }

    #[test]
    fn opaque_first_and_no_partial_rewrite(){
        let p=Bytes::from([packet(8192,13),packet(8192,7)].concat());
        let mut r=Reader::new(2);
        assert_eq!(r.rewrite(p.clone(),true),p);
        assert_eq!(r.pairs,0);
        let r0=Bytes::from(packet(8192,33));
        let bad=[vec![1,0,0,0,1,0],vec![0,255,255,255,255],
                 vec![0,0,0,0,2,18,0],vec![0,0,0,0,3,10,128,0],
                 vec![0,0,0,0,5,10,255,255,255,1],vec![0,0,0,0,4,10,0,10,0]];
        for bad in bad{
            let mut r=Reader::new(3);
            r.rewrite(r0.clone(),false);
            let b=Bytes::from([&p[..],&bad[..]].concat());
            assert_eq!(r.rewrite(b.clone(),true),b);
            assert!(r.disabled);
            assert_eq!(r.rewrite(p.clone(),true),p);
            assert_eq!(r.pairs,0);
        }
        let mut r=Reader::new(3);
        r.rewrite(r0,false);
        let chunk=r.rewrite(p.clone(),true);
        let (flat,sizes)=unpack(&chunk);
        assert_eq!(flat,unpack(&p).0);
        assert_eq!(sizes,vec![16384]);
    }

    #[test]
    fn unmerged_record_never_waits(){
        let mut r=Reader::new(1);
        for n in [0,1,1024,130,16384,8192,40960]{
            let mut b=packet(n,33);
            b.extend_from_slice(&[0,0,0,0,0]);
            let sent=r.rewrite(Bytes::copy_from_slice(&b),true);
            assert_eq!(sent,&b[..]);
        }
        assert_eq!(r.pairs,0);
    }

    #[tokio::test(flavor="current_thread")]
    async fn two_h2_hops_keep_trailers_flow_control_and_order(){
        for trailer in [false,true]{
            for mode in [1,2,3,4,5]{
                tokio::time::timeout(std::time::Duration::from_secs(3),async{
                    let request=||Request::post("https://a/grpc/Tun").version(Version::HTTP_2)
                        .header("content-type","application/grpc").body(()).unwrap();
                    let(a,b)=tokio::io::duplex(8192);
                    let(mut client,conn)=h2::client::handshake(a).await.unwrap();
                    let drive_client=tokio::spawn(conn);
                    let(_res,mut tx)=client.send_request(request(),false).unwrap();
                    let mut edge=h2::server::handshake(b).await.unwrap();
                    let(req,_reply)=edge.accept().await.unwrap().unwrap();
                    let drive_edge=tokio::spawn(async move{let _=edge.accept().await;});
                    let(a,b)=tokio::io::duplex(4096);
                    let(mut peer,conn)=h2::client::handshake(a).await.unwrap();
                    let drive_peer=tokio::spawn(conn);
                    let(_upres,send)=peer.send_request(request(),false).unwrap();
                    let mut origin=h2::server::handshake(b).await.unwrap();
                    let(req2,_upreply)=origin.accept().await.unwrap().unwrap();
                    let drive_origin=tokio::spawn(async move{let _=origin.accept().await;});
                    let mut rx=req2.into_body();
                    let filter=Reader::new(mode);
                    filter.gate.store(true,Ordering::Release);
                    let transfer=forward_body(Body::Direct(Downstream::new(req.into_body(),None)),send,
                          None,None,UploadPairMode::Disabled,Some(Box::new(filter)),||{});
                    let mut payload=Vec::new();
                    for i in 0..84 {payload.extend(packet(if i%5==1 {3072}else{8192},i as u8));}
                    let expected=unpack(&payload).0;
                    let write=async move{
                        let p=Bytes::from(payload);
                        for (i,t) in p.chunks(14000).enumerate(){
                            tx.send_data(Bytes::copy_from_slice(t),false).unwrap();
                            if i%7==3 {tokio::task::yield_now().await;}
                        }
                        if trailer {
                            let mut h=HeaderMap::new();h.insert("message-done","ok".parse().unwrap());
                            tx.send_trailers(h).unwrap();
                        }else {tx.send_data(Bytes::new(),true).unwrap();}
                    };
                    let drain=async move{
                        let mut v=Vec::new();
                        while let Some(p)=rx.data().await {
                            let d=p.unwrap();v.extend_from_slice(&d);
                            rx.flow_control().release_capacity(d.len()).unwrap();
                            tokio::task::yield_now().await;
                        }
                        assert_eq!(rx.flow_control().used_capacity(),0);
                        let t=rx.trailers().await.unwrap();
                        assert_eq!(t.is_some(),trailer);
                        if let Some(t)=t {assert_eq!(t["message-done"],"ok");}
                        assert_eq!(unpack(&v).0,expected);
                    };
                    let(r,_,_)=tokio::join!(transfer,write,drain);
                    r.unwrap();
                    drive_origin.abort();drive_peer.abort();drive_edge.abort();drive_client.abort();
                }).await.unwrap();
            }
        }
    }
}
