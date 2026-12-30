"""Queue origin credit without waking a parked driver when both windows are ample."""
from pathlib import Path
import hashlib
assert __debug__
def once(s,a,b):
 assert s.count(a)==1,(a,s.count(a))
 return s.replace(a,b)
def read(name,expected):
 p=Path(name)
 assert hashlib.sha256(p.read_bytes()).hexdigest()==expected,(name,hashlib.sha256(p.read_bytes()).hexdigest())
 return p,p.read_text()
def save(p,s):
 p.write_bytes(s.encode())
 print('paired',p,hashlib.sha256(p.read_bytes()).hexdigest())
p,s=read('h2/src/proto/streams/flow_control.rs','e2a10d265dd540a079a65884d914e03f68a23d864f8e900cd1b557028332c8c6')
s=once(s,'    batch_updates: Option<bool>,','''    batch_updates: Option<bool>,
    pub(super) join_release: bool,''')
s=once(s,'            batch_updates: None,','''            batch_updates: None,
            join_release: false,''')
save(p,s)
p,s=read('h2/src/proto/streams/recv.rs','9ce0c3e4f532213ce6e0c54755f936c31fa42d8983b91180179e0a6e2ad7abd4')
mark='        self.release_connection_capacity(capacity, task);'
s=once(s,mark,'''        // A release never consumes peer credit. Both queued updates will
        // still be buffered first on the next poll (including incoming
        // DATA, a reset or any send). Only omit a separate wake while
        // *both* windows can already accept multiple full-sized frames.
        // Leave the actual waker installed for low-water or write events.
        let mut no_notify = None;
        let task = if stream.recv_flow.join_release
            && stream.state.is_recv_streaming()
            && stream.recv_flow.window_size() >= 96 * 1024
            && self.flow.window_size() >= 128 * 1024
        {
            &mut no_notify
        } else {
            task
        };
''' +mark)
save(p,s)
p,s=read('h2/src/proto/streams/streams.rs','1394fed7c028f0bf9644b8acce90aec4369a5c01fc3896fae716479e60bd326d')
mark='    pub fn batch_window_updates(&mut self, additional_quarter: bool) {'
s=once(s,mark,'''    pub fn join_origin_updates(&mut self) {
        let mut me = self.inner.lock().unwrap();
        let mut stream = me.store.resolve(self.key);
        stream.recv_flow.join_release = true;
    }

'''+mark)
save(p,s)
p,s=read('h2/src/share.rs','6ef5f03fee7f41274ad89f3720b670a650bfaac44ace1f7598a61787ba6a8c7b')
mark='    /// Delay updates while this receive stream still has enough peer credit.'
s=once(s,mark,'''    /// Avoid waking the local origin driver solely for non-urgent credit.
    #[doc(hidden)]
    pub fn join_origin_updates(&mut self) {
        self.inner.inner.join_origin_updates();
    }

'''+mark)
save(p,s)
p,s=read('src/direct.rs','b85566e85cdb6e3a03f6ca4fd7391fc55d298a62e186abda0eb35d1ac401e527')
mark='        if !self.eager_upload && !long_xhttp_post && *GRPC_BATCH {'
s=once(s,mark,'''        static JOIN: LazyLock<u8> = LazyLock::new(|| {
            match std::env::var("CADDY_SE_EXPERIMENT_H2_JOIN_UPDATES").as_deref() {
                Ok("1") => 1,
                Ok("2") => 2,
                Ok("3") => 3,
                _ => 0,
            }
        });
        // Only origin response streams. The public connection is unaffected.
        let mask = if self.eager_upload { 2 } else { 1 };
        if (*JOIN & mask) != 0 && !response.body().is_end_stream() {
            response.body_mut().join_origin_updates();
        }
'''+mark)
s=once(s,'                    body.batch_window_updates_balanced();','''                    body.batch_window_updates_balanced();
                    body.join_origin_updates();''')
s+="\n// The application releases a complete burst only after the driver has\n// parked. An update with ample remaining credit should be picked up by\n// the next useful socket turn. A small or depleted window must wake now.\n// All second bursts are deliberately larger than both initial windows.\n#[cfg(test)]\n#[tokio::test(flavor = \"current_thread\")]\nasync fn origin_updates_make_progress_without_another_request() {\n    for (stream_kib, pool_kib, first_kib, paired, wake) in [\n        (256, 512, 128, false, true),\n        (256, 512, 128, true, false),\n        (256, 512, 240, true, true),\n        (512, 256, 240, true, true),\n        (64, 128, 48, true, true),\n        (512, 1024, 256, true, false),\n    ] {\n        timeout(Duration::from_secs(8), async {\n            let first = first_kib * 1024;\n            let (left,right) = tokio::io::duplex(3071);\n            let (go,wait) = tokio::sync::oneshot::channel::<()>();\n            let server = tokio::spawn(async move {\n                let mut srv=h2::server::handshake(right).await.unwrap();\n                let (_,mut respond)=srv.accept().await.unwrap().unwrap();\n                let mut send=respond.send_response(Response::new(()),false).unwrap();\n                tokio::spawn(async move {\n                    send.send_data(Bytes::from(vec![61;first]),false).unwrap();\n                    wait.await.unwrap();\n                    send.send_data(Bytes::from(vec![82;2_101_091]),true).unwrap();\n                });\n                while srv.accept().await.is_some() {}\n            });\n            let (client,mut conn)=h2::client::Builder::new()\n                .initial_window_size(stream_kib*1024)\n                .initial_connection_window_size(pool_kib*1024)\n                .handshake::<_, Bytes>(left).await.unwrap();\n            let turns=Arc::new(AtomicUsize::new(0));\n            let counted=turns.clone();\n            let drive=tokio::spawn(poll_fn(move |cx| {\n                counted.fetch_add(1,Ordering::Relaxed);\n                Pin::new(&mut conn).poll(cx)\n            }));\n            let mut client=client.ready().await.unwrap();\n            let req=Request::get(\"http://origin/receive\").body(()).unwrap();\n            let (head,_out)=client.send_request(req,true).unwrap();\n            let mut body=head.await.unwrap().into_body();\n            body.batch_window_updates_balanced();\n            if paired { body.join_origin_updates(); }\n            let mut got=0;\n            while got<first {\n                let bytes=body.data().await.unwrap().unwrap();\n                assert!(bytes.iter().all(|b|*b==61));\n                got+=bytes.len();\n            }\n            assert_eq!(got,first);\n            for _ in 0..8 { tokio::task::yield_now().await; }\n            let prior=turns.load(Ordering::Relaxed);\n            assert_eq!(body.flow_control().used_capacity(),first);\n            body.flow_control().release_capacity(first).unwrap();\n            for _ in 0..8 { tokio::task::yield_now().await; }\n            assert_eq!(turns.load(Ordering::Relaxed)!=prior,wake,\"{stream_kib}/{pool_kib}/{first_kib} join={paired}\");\n            go.send(()).unwrap();\n            let mut second=0;\n            while let Some(data)=body.data().await {\n                let bytes=data.unwrap();\n                assert!(bytes.iter().all(|b|*b==82));\n                second+=bytes.len();\n                body.flow_control().release_capacity(bytes.len()).unwrap();\n            }\n            assert_eq!(second,2_101_091);\n            assert_eq!(body.flow_control().used_capacity(),0);\n            drive.abort();\n            server.abort();\n        }).await.unwrap();\n    }\n}\n"
save(p,s)
