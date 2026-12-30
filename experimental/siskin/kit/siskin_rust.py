"""Bound the optional application read buffer within each process."""
import hashlib,tern_rust
original=dict(tern_rust.original)
original.update({'se_io.rs':'152a40cfe70cf0a4bfc0362f63992353340caff2b632a5b8f7e8e5fc6e8435ef',
                 'io_test.rs':'5d5aa2608d42781ff60212c8639e8ba62fb47a8387c6d643695655419267a59f'})
def buffer(s):
 s=tern_rust.edit(s,r'''#[derive(Default, Debug)]
pub(crate) struct DeframerVecBuffer {''',r'''// A permit only authorizes holding one expanded application read buffer.
// No storage or contents are shared across connections. Partial records
// still use the normal parser's limits, even when no permit is available.
#[cfg(feature = "std")]
const SE_SLAB_SLOTS: usize = 16;

#[cfg(feature = "std")]
static SE_SLAB_USED: core::sync::atomic::AtomicUsize =
    core::sync::atomic::AtomicUsize::new(0);

#[cfg(feature = "std")]
fn se_slab_budget(mode: Option<&str>) -> u8 {
    match mode {
        Some("1") => 1,
        None | Some("4") => 4,
        Some("8") => 8,
        _ => 0,
    }
}

#[cfg(feature = "std")]
#[derive(Debug)]
struct SeSlabPermit;

#[cfg(feature = "std")]
impl SeSlabPermit {
    fn acquire() -> Option<Self> {
        use core::sync::atomic::Ordering::Relaxed;
        // This is a count, never a mechanism for publishing client data.
        SE_SLAB_USED.fetch_update(Relaxed, Relaxed, |n| {
            if n < SE_SLAB_SLOTS { Some(n + 1) } else { None }
        }).ok().map(|_| Self)
    }
}

#[cfg(feature = "std")]
impl Drop for SeSlabPermit {
    fn drop(&mut self) {
        use core::sync::atomic::Ordering::Relaxed;
        let old = SE_SLAB_USED.fetch_sub(1, Relaxed);
        debug_assert!(old > 0 && old <= SE_SLAB_SLOTS);
    }
}

#[derive(Default, Debug)]
pub(crate) struct DeframerVecBuffer {''')
 s=tern_rust.edit(s,r'''    se_burst_reads: u8,''',r'''    se_burst_reads: u8,
    #[cfg(feature = "std")]
    se_slab: Option<SeSlabPermit>,''')
 s=tern_rust.edit(s,r'''        if in_handshake {
            self.se_burst_reads = 0;
        } else if new_bytes >= 4096 {
            static BUDGET: std::sync::OnceLock<u8> = std::sync::OnceLock::new();
            self.se_burst_reads = *BUDGET.get_or_init(|| {
                match std::env::var("CADDY_SE_EXPERIMENT_TLS_SLAB").as_deref() {
                    Ok("1") => 1,
                    Ok("4") => 4,
                    Ok("8") => 8,
                    _ => 0,
                }
            });
        } else {
            self.se_burst_reads = self.se_burst_reads.saturating_sub(1);
        }
''',r'''        if in_handshake {
            self.se_burst_reads = 0;
        } else if new_bytes >= 4096 {
            static BUDGET: std::sync::OnceLock<u8> = std::sync::OnceLock::new();
            let budget = *BUDGET.get_or_init(|| {
                match std::env::var("CADDY_SE_EXPERIMENT_TLS_SLAB") {
                    Err(std::env::VarError::NotPresent) => se_slab_budget(None),
                    Ok(value) => se_slab_budget(Some(&value)),
                    Err(_) => 0,
                }
            });
            if budget != 0 && self.se_slab.is_none() {
                self.se_slab = SeSlabPermit::acquire();
            }
            self.se_burst_reads = if self.se_slab.is_some() { budget } else { 0 };
        } else {
            self.se_burst_reads = self.se_burst_reads.saturating_sub(1);
        }
''')
 s=tern_rust.edit(s,r'''            self.buf.shrink_to(need_capacity);''',r'''            self.buf.shrink_to(need_capacity);
        }

        // Do not hand the slot to another connection before the expanded
        // buffer is no longer needed. No clock or lock on the read path.
        if self.used == 0 && !burst {
            self.se_slab = None;''')
 return s

def harness(s):
 s=tern_rust.edit(s,'let pick=std::env::var("CADDY_SE_EXPERIMENT_TLS_SLAB").unwrap();','let pick=std::env::var("CADDY_SE_EXPERIMENT_TLS_SLAB").unwrap_or_else(|_|String::from("4"));')
 assert s.endswith('}\n}\n')
 return s[:-2]+r'''
// The following cases run serially in the standalone harness. Only the
// concurrency case deliberately exercises reservations from other threads.
fn live() -> usize {
    SE_SLAB_USED.load(std::sync::atomic::Ordering::Relaxed)
}

#[test]
fn slab_configuration_is_closed_and_explicit() {
    assert_eq!(se_slab_budget(None), 4);
    for v in [1u8,4,8] {
        assert_eq!(se_slab_budget(Some(&v.to_string())), v);
    }
    for v in ["", "0", "7", "-1", "32", "1 ", "true"] {
        assert_eq!(se_slab_budget(Some(v)), 0);
    }
}

#[test]
fn reservation_cap_and_raii() {
    use std::sync::{Arc,Barrier};
    assert_eq!(live(), 0);
    for _ in 0..4 {
        let n=2*SE_SLAB_SLOTS;
        let gate=Arc::new(Barrier::new(n+1));
        let threads:Vec<_>=(0..n).map(|_| {
            let g=gate.clone();
            std::thread::Builder::new().stack_size(256*1024).spawn(move|| {
                g.wait();
                let p=SeSlabPermit::acquire();
                g.wait();
                g.wait();
                p.is_some()
            }).unwrap()
        }).collect();
        gate.wait();
        gate.wait();
        let held=live();
        let extra=SeSlabPermit::acquire();
        gate.wait();
        let winners:usize=threads.into_iter().map(|t|t.join().unwrap() as usize).sum();
        assert_eq!(held,SE_SLAB_SLOTS);
        assert!(extra.is_none());
        assert_eq!(winners,SE_SLAB_SLOTS);
        assert_eq!(live(),0);
    }
}

#[test]
fn full_slots_keep_ordinary_reads_and_recover() {
    let pick=std::env::var("CADDY_SE_EXPERIMENT_TLS_SLAB").ok();
    let budget=se_slab_budget(pick.as_deref());
    assert_eq!(live(),0);
    {
        let mut leases:Vec<_>=(0..SE_SLAB_SLOTS).map(|_|SeSlabPermit::acquire().unwrap()).collect();
        let mut b=DeframerVecBuffer::default();
        for x in 0..3 {
            let mut r=io::repeat(x as u8);
            let n=b.read(&mut r,false).unwrap();
            assert_eq!(n,4096);
            assert!(b.filled().iter().all(|c|*c==x));
            assert!(b.se_slab.is_none());
            b.discard(n);
        }
        drop(leases.pop());
        let mut r=io::repeat(17);
        let n=b.read(&mut r,false).unwrap();
        assert_eq!(n,4096);
        assert_eq!(b.se_slab.is_some(),budget!=0);
        b.discard(n);
        let k=b.read(&mut r,false).unwrap();
        assert_eq!(k,if budget==0 {4096}else{MAX_WIRE_SIZE});
        assert_eq!(live(),SE_SLAB_SLOTS-1+((budget!=0) as usize));
        b.discard(k);
        for _ in 0..budget {
            let mut tiny=&b"e"[..];
            assert_eq!(b.read(&mut tiny,false).unwrap(),1);
            b.discard(1);
        }
        let mut tiny=&b"e"[..];
        assert_eq!(b.read(&mut tiny,false).unwrap(),1);
        assert!(b.se_slab.is_none());
        assert_eq!(b.buf.len(),4096);
        assert_eq!(live(),SE_SLAB_SLOTS-1);
        drop(leases);
        assert_eq!(live(),0);
    }
    assert_eq!(live(),0);
}

#[test]
fn interleaved_sockets_never_share_buffers() {
    assert_eq!(live(),0);
    let count=3*SE_SLAB_SLOTS;
    let mut list:Vec<_>=(0..count).map(|_|DeframerVecBuffer::default()).collect();
    let budget=se_slab_budget(std::env::var("CADDY_SE_EXPERIMENT_TLS_SLAB").ok().as_deref());
    for round in 0..3 {
        for (i,b) in list.iter_mut().enumerate() {
            let mut r=io::repeat((i+round*count) as u8);
            let first=b.read(&mut r,false).unwrap();
            assert!(first>=4096);
            b.discard(first-7);
            assert_eq!(b.filled().len(),7);
            assert!(live()<=SE_SLAB_SLOTS);
        }
        assert_eq!(live(), if budget==0 {0} else {SE_SLAB_SLOTS});
        for (i,b) in list.iter_mut().enumerate().rev() {
            let mut tail=&b"end"[..];
            assert_eq!(b.read(&mut tail,false).unwrap(),3);
            assert_eq!(&b.filled()[..7],&[(i+round*count)as u8;7]);
            assert_eq!(&b.filled()[7..],b"end");
            b.discard(10);
        }
        list.rotate_left(5);
    }
    drop(list);
    assert_eq!(live(),0);
}

#[test]
fn handshake_and_partial_read_after_lease() {
    struct Pending;
    impl io::Read for Pending {
        fn read(&mut self,_:&mut [u8])->io::Result<usize>{Err(io::ErrorKind::WouldBlock.into())}
    }
    assert_eq!(live(),0);
    {
        let mut b=DeframerVecBuffer::default();
        let mut r=io::repeat(43);
        assert_eq!(b.read(&mut r,false).unwrap(),4096);
        b.discard(4051);
        let prior=live();
        assert_eq!(b.read(&mut Pending,false).unwrap_err().kind(),io::ErrorKind::WouldBlock);
        assert_eq!(b.filled(),&[43;45]);
        assert_eq!(live(),prior);
        b.discard(45);
        assert_eq!(b.read(&mut r,true).unwrap(),4096);
        assert_eq!(b.se_burst_reads,0);
        assert_eq!(b.buf.len(),4096);
        assert_eq!(live(),0);
        while b.filled().len()<65535 {
            assert!(b.read(&mut r,true).unwrap()>0);
        }
        assert_eq!(b.filled().len(),65535);
        assert!(b.read(&mut r,true).is_err());
        b.discard(65535);
        assert_eq!(b.read(&mut r,false).unwrap(),4096);
        assert_eq!(b.filled(),&[43;4096]);
    }
    assert_eq!(live(),0);
}
'''+s[-2:]

def apply(store):
 out=tern_rust.apply(store)
 for n,f in [('se_io.rs',buffer),('io_test.rs',harness)]:
  assert hashlib.sha256(store[n]).hexdigest()==original[n] and out[n]==store[n]
  out[n]=f(store[n].decode('utf-8')).encode('utf-8')
 return out
