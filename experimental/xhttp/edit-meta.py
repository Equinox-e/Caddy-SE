from pathlib import Path
import sys,difflib
root,out=map(Path,sys.argv[1:])
diff=[]
def load(name):
 global path,old,s
 path=root/'src'/name
 old=s=path.read_text()
def replace(a,b):
 global s
 assert s.count(a)==1,(a,s.count(a))
 s=s.replace(a,b)
def save():
 diff.extend(difflib.unified_diff(old.splitlines(True),s.splitlines(True),'a/src/'+path.name,'b/src/'+path.name))
 path.write_text(s)
 (out.parent/(path.stem+'-final.rs')).write_text(s)
load('direct.rs')
replace('pub struct Downstream {','''#[derive(Default, Copy, Clone, PartialEq, Eq, Debug)]
pub(crate) struct RouteMeta {
    shard: u8,
    pub(crate) prefer_h2: bool,
    pub(crate) yield_first: bool,
}

impl RouteMeta {
    pub(crate) fn new(shard: Option<UpstreamShard>) -> Self {
        // Only 1, 2 and 4 upstream pools are supported.
        let shard = shard.map_or(0, |s| u8::try_from(s.0).expect("pool index fits u8"));
        Self { shard, ..Self::default() }
    }

    fn from_extensions(ext: &http::Extensions) -> Self {
        Self {
            prefer_h2: ext.get::<UseH2ForPacket>().is_some(),
            yield_first: ext.get::<YieldBeforeCoalescedPacket>().is_some(),
            ..Self::new(ext.get::<UpstreamShard>().copied())
        }
    }
}

pub struct Downstream {
    pub(crate) route: Option<RouteMeta>,''')
replace('Self { source, upload, data_done: false, finished: false, inline_response: false }','Self { source, upload, data_done: false, finished: false, inline_response: false, route: None }')
replace('        let packet_http1 = self.packet_http1.as_ref().filter(|_| !two_data)\n            .filter(|_| request.extensions().get::<UseH2ForPacket>().is_none());','''        let route = match request.body() {
            Body::Direct(d) => d.route,
            _ => None,
        };
        if route.is_some() {
            static SEEN: std::sync::Once = std::sync::Once::new();
            SEEN.call_once(|| eprintln!("inline routing metadata used"));
        }
        let packet_http1 = self.packet_http1.as_ref().filter(|_| !two_data)
            .filter(|_| route.map_or_else(|| request.extensions().get::<UseH2ForPacket>().is_none(), |m| !m.prefer_h2));''')
replace('        let shard = parts.extensions.get::<UpstreamShard>().map_or(0, |shard| shard.0);','''        let shard = route.map_or_else(|| parts.extensions.get::<UpstreamShard>().map_or(0, |s| s.0), |m| m.shard as usize);''')
replace('if request.extensions().get::<YieldBeforeCoalescedPacket>().is_some() && !data.is_empty() {','if route.map_or_else(|| request.extensions().get::<YieldBeforeCoalescedPacket>().is_some(), |m| m.yield_first) && !data.is_empty() {')
replace('    fn from_extensions(ext:', '    #[cfg(test)]\n    fn from_extensions(ext:')
s+="""
#[cfg(test)]
mod inline_meta_tests {
    use super::*;
    use std::alloc::{GlobalAlloc, Layout, System};
    use std::cell::Cell;
    use std::hint::black_box;
    thread_local! { static COUNT: Cell<Option<usize>> = const { Cell::new(None) }; }
    struct TestAllocator;
    #[global_allocator]
    static ALLOC: TestAllocator = TestAllocator;
    // Test binary only. Delegate the unmodified layout and pointer to System.
    unsafe impl GlobalAlloc for TestAllocator {
        unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
            COUNT.with(|c| if let Some(n)=c.get() { c.set(Some(n.saturating_add(1))) });
            unsafe { System.alloc(layout) }
        }
        unsafe fn dealloc(&self, ptr: *mut u8, layout: Layout) {
            unsafe { System.dealloc(ptr,layout) }
        }
    }

    #[test]
    fn inline_meta_routes() {
        for shard in [None,Some(0),Some(1),Some(2),Some(3)] {
            for flags in 0..4 {
                let mut ext=http::Extensions::new();
                if let Some(i)=shard { ext.insert(UpstreamShard(i)); }
                if flags&1!=0 { ext.insert(UseH2ForPacket); }
                if flags&2!=0 { ext.insert(YieldBeforeCoalescedPacket); }
                let mut m=RouteMeta::new(shard.map(UpstreamShard));
                m.prefer_h2=flags&1!=0;
                m.yield_first=flags&2!=0;
                assert_eq!(m,RouteMeta::from_extensions(&ext));
                assert_eq!(m.shard as usize,shard.unwrap_or(0));
            }
        }
    }
    #[test]
    fn inline_meta_cost() {
        let count = |inline:bool| {
            COUNT.with(|c|c.set(Some(0)));
            for n in 0..1024 {
                let shard=UpstreamShard(black_box(n&1));
                if inline {
                    black_box(Some(RouteMeta::new(Some(shard))));
                } else {
                    let mut ext=http::Extensions::new();
                    ext.insert(shard);
                    black_box(ext);
                }
            }
            COUNT.with(|c|c.take().unwrap())
        };
        let old=count(false);
        let new=count(true);
        eprintln!("META_TEST extensions_alloc={} inline_alloc={} body_bytes={} downstream_bytes={} metadata_bytes={}",old,new,std::mem::size_of::<Body>(),std::mem::size_of::<Downstream>(),std::mem::size_of::<Option<RouteMeta>>());
        assert_eq!(new,0);
        assert!(old>=1024);
    }
}
"""
save()
load("front.rs")
replace('async fn serve_stream(\n    flush_headers:', '''async fn serve_stream(
    route: Option<crate::direct::RouteMeta>,
    flush_headers:''')
replace('    let request = request.map(|body| Body::Direct(Downstream::new(body, None)));','''    let request = request.map(|body| {
        let mut d=Downstream::new(body, None);
        d.route=route;
        Body::Direct(d)
    });''')
replace('    let upstream_shard = UpstreamShard::for_frontend();','''    static INLINE_META: std::sync::LazyLock<bool> = std::sync::LazyLock::new(||
        std::env::var_os("CADDY_SE_EXPERIMENT_XHTTP_INLINE_META").is_some_and(|v| v=="1"));
    let upstream_shard = UpstreamShard::for_frontend();
    let route_template = (*INLINE_META).then(|| crate::direct::RouteMeta::new(upstream_shard));''')
replace('        if let Some(shard) = upstream_shard {\n            request.extensions_mut().insert(shard);\n        }','''        let mut route = route_template;
        if route.is_none() {
            if let Some(shard) = upstream_shard {
                request.extensions_mut().insert(shard);
            }
        }''')
for typ,field in [('UseH2ForPacket','prefer_h2'),('YieldBeforeCoalescedPacket','yield_first')]:
 k='request.extensions_mut().insert('+typ+');'
 replace(k,'if let Some(m)=route.as_mut() { m.'+field+'=true; } else { '+k+' }')
replace('        let stream = serve_stream(\n            flush_headers,','''        let stream = serve_stream(
            route,
            flush_headers,''')
replace('    let Ok(mut response) = relay_request(&router, request, deferred).await;','''    let relay = relay_request(&router, request, deferred);
    #[cfg(test)] {
        static REPORT: std::sync::Once=std::sync::Once::new();
        REPORT.call_once(|| eprintln!("META_RELAY future_bytes={}",std::mem::size_of_val(&relay)));
    }
    let Ok(mut response) = relay.await;''')
save()
out.write_text(''.join(diff))
