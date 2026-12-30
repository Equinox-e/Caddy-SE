#[cfg(test)]
mod origin_batch_checks {
    use std::{io, pin::Pin, sync::{Arc, Mutex}, task::{Context,Poll},time::Duration};
    use bytes::Bytes;
    use http::{Request,Response,HeaderMap};
    use tokio::{io::{self as tio,AsyncRead,AsyncWrite,ReadBuf},time::timeout};
    struct Capture { io:tio::DuplexStream, sizes:Arc<Mutex<Vec<usize>>> }
    impl AsyncRead for Capture {
        fn poll_read(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&mut ReadBuf<'_>)->Poll<io::Result<()>>{
            Pin::new(&mut self.io).poll_read(cx,buf)
        }
    }
    impl AsyncWrite for Capture {
        fn poll_write(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&[u8])->Poll<io::Result<usize>> {
            let r=Pin::new(&mut self.io).poll_write(cx,buf);
            if let Poll::Ready(Ok(n))=&r {self.sizes.lock().unwrap().push(*n);}
            r
        }
        fn poll_flush(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
            Pin::new(&mut self.io).poll_flush(cx)
        }
        fn poll_shutdown(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>> {
            Pin::new(&mut self.io).poll_shutdown(cx)
        }
        fn is_write_vectored(&self)->bool {true}
        fn poll_write_vectored(mut self:Pin<&mut Self>,cx:&mut Context<'_>,buf:&[io::IoSlice<'_>])->Poll<io::Result<usize>> {
            let r=Pin::new(&mut self.io).poll_write_vectored(cx,buf);
            if let Poll::Ready(Ok(n))=&r {self.sizes.lock().unwrap().push(*n);}
            r
        }
    }

    async fn exchange(enable:bool,capacity:usize,lens:&[usize],trailers:bool,wait_first:bool)->Vec<usize> {
        let (client_io,server_io)=tio::duplex(capacity);
        let sizes=Arc::new(Mutex::new(Vec::new()));
        let mut builder=h2::client::Builder::new();
        if enable {builder.pack_ready_origin();}
        let io=Capture{io:client_io,sizes:sizes.clone()};
        let (mut client,connection)=builder.handshake::<_,Bytes>(io).await.unwrap();
        let sending=tokio::spawn(connection);
        let (confirm,confirmed)=tokio::sync::oneshot::channel();
        let (ack,first)=tokio::sync::oneshot::channel();
        let receiving=tokio::spawn(async move {
            let mut connection=h2::server::handshake(server_io).await.unwrap();
            let (request,mut response)=connection.accept().await.unwrap().unwrap();
            let mut body=request.into_body();
            let mut all=Vec::new();
            let mut ack=Some(ack);
            while let Some(data)=tokio::select!{
                biased;
                item=body.data()=>item,
                other=connection.accept()=>panic!("unexpected stream {other:?}"),
            } {
                let b=data.unwrap();
                if let Some(notify)=ack.take() {let _=notify.send(b.len());}
                all.extend_from_slice(&b);
                body.flow_control().release_capacity(b.len()).unwrap();
            }
            if trailers {
                let metadata=body.trailers().await.unwrap().unwrap();
                assert_eq!(metadata["x-check"],"complete");
            }
            response.send_response(Response::new(()),true).unwrap();
            tokio::select! {
                confirmed=confirmed=>confirmed.unwrap(),
                other=connection.accept()=>panic!("extra stream {other:?}"),
            }
            all
        });
        let req=Request::builder().method("POST").uri("http://origin/test").body(()).unwrap();
        let (response,mut sender)=client.send_request(req,false).unwrap();
        let mut expected=Vec::new();
        let mut first=Some(first);
        for (i,&n) in lens.iter().enumerate(){
            let payload=Bytes::from((0..n).map(|p|((i*71+p)%251) as u8).collect::<Vec<_>>());
            expected.extend_from_slice(&payload);
            sender.send_data(payload,i+1==lens.len()&&!trailers).unwrap();
            if i==0 && wait_first {
                // No next frame exists before the origin confirms receipt.
                assert_eq!(first.take().unwrap().await.unwrap(),n);
            }
        }
        if trailers {
            let mut tail=HeaderMap::new();
            tail.insert("x-check","complete".parse().unwrap());
            sender.send_trailers(tail).unwrap();
        }
        assert_eq!(response.await.unwrap().status(),http::StatusCode::OK);
        confirm.send(()).unwrap();
        assert_eq!(receiving.await.unwrap(),expected);
        sending.abort();
        let _=sending.await;
        let result=sizes.lock().unwrap().clone();
        result
    }
    #[tokio::test(flavor="current_thread")]
    async fn queued_data_takes_fewer_writes(){
        timeout(Duration::from_secs(8),async{
            let before=exchange(false,131072,&[8192;6],false,false).await;
            let after=exchange(true,131072,&[8192;6],false,false).await;
            println!("input six 8KiB frames, before {before:?}, after {after:?}");
            assert!(after.len()<before.len());
            assert_eq!(before.iter().sum::<usize>()-after.iter().sum::<usize>(),3*9,"three redundant DATA headers");
            let one=exchange(false,131072,&[8193,8192],false,false).await;
            let two=exchange(true,131072,&[8193,8192],false,false).await;
            assert_eq!(one.iter().sum::<usize>(),two.iter().sum::<usize>(),"respect default frame size");
        }).await.unwrap();
    }
    #[tokio::test(flavor="current_thread")]
    async fn backpressure_trailers_and_credit(){
        timeout(Duration::from_secs(10),async {
            for cap in [95,513,8197,16395,65536] {
                for trailers in [false,true] {
                    let lens=[1,255,256,257,8189,8192,8193,16000,16383,16384,16385,0,1025,2];
                    let writes=exchange(true,cap,&lens,trailers,false).await;
                    assert!(writes.iter().all(|n|*n>0));
                    if cap==95 {assert!(writes.len()>500);}
                }
            }
        }).await.unwrap();
    }
    #[tokio::test(flavor="current_thread")]
    async fn lone_frame_makes_progress(){
        timeout(Duration::from_secs(5),async{
            for n in [19,256,8192,16384] {
                exchange(true,213,&[n,1024],true,true).await;
            }
        }).await.unwrap();
    }
    async fn concurrent(cancel:bool) {
        let (client_io, server_io)=tio::duplex(791);
        let mut builder=h2::client::Builder::new();
        builder.pack_ready_origin();
        let (mut client,connection)=builder.handshake::<_,Bytes>(client_io).await.unwrap();
        let sending=tokio::spawn(connection);
        let (confirm,mut confirmed)=tokio::sync::oneshot::channel();
        let server=tokio::spawn(async move {
            let mut connection=h2::server::handshake(server_io).await.unwrap();
            let mut handles=Vec::new();
            loop {
                let (request,mut response)=tokio::select!{
                    biased;
                    complete=&mut confirmed=>{complete.unwrap();break;}
                    item=connection.accept()=>item.unwrap().unwrap(),
                };
                let expected=match request.uri().path(){"/a"=>0x37,"/b"=>0xe2,"/cancel"=>0x54,_=>unreachable!()};
                handles.push(tokio::spawn(async move{
                    let mut b=request.into_body();
                    let mut count=0;
                    while let Some(data)=b.data().await {
                        let data=match data {
                          Err(e) if expected==0x54=>{assert_eq!(e.reason(),Some(h2::Reason::CANCEL));return 0;},
                          other=>other.unwrap()
                        };
                        assert!(data.iter().all(|n|*n==expected));
                        count+=data.len();
                        b.flow_control().release_capacity(data.len()).unwrap();
                    }
                    assert_ne!(expected,0x54);
                    assert_eq!(count,12*8192);
                    response.send_response(Response::new(()),true).unwrap();
                    count
                }));
            }
            let mut total=0;
            for h in handles {total+=h.await.unwrap();}
            assert_eq!(total,24*8192);
        });
        let req=|path:&str|Request::builder().method("POST").uri(format!("http://origin/{path}")).body(()).unwrap();
        let (ra,mut a)=client.send_request(req("a"),false).unwrap();
        client=client.ready().await.unwrap();
        let (rb,mut b)=client.send_request(req("b"),false).unwrap();
        if cancel {
            client=client.ready().await.unwrap();
            let (_r,mut c)=client.send_request(req("cancel"),false).unwrap();
            c.send_data(Bytes::from(vec![0x54;8192]),false).unwrap();
            c.send_reset(h2::Reason::CANCEL);
        }
        let x=Bytes::from(vec![0x37;8192]);
        let y=Bytes::from(vec![0xe2;8192]);
        for i in 0..12 {
            a.send_data(x.clone(),i==11).unwrap();
            b.send_data(y.clone(),i==11).unwrap();
        }
        assert_eq!(ra.await.unwrap().status(),http::StatusCode::OK);
        assert_eq!(rb.await.unwrap().status(),http::StatusCode::OK);
        confirm.send(()).unwrap();
        server.await.unwrap();
        sending.abort();
        let _=sending.await;
    }
    #[tokio::test(flavor="current_thread")]
    async fn multiplexed_streams_never_mix(){
        timeout(Duration::from_secs(8),concurrent(false)).await.unwrap();
    }
    #[tokio::test(flavor="current_thread")]
    async fn cancelled_request_does_not_break_other_streams(){
        timeout(Duration::from_secs(8),concurrent(true)).await.unwrap();
    }
}
