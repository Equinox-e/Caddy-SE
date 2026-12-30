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
