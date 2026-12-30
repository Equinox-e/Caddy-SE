#![allow(dead_code)]
extern crate alloc;
mod msgs {
    pub mod message { pub const MAX_WIRE_SIZE: usize=16_384+2048+5; }
}
mod admission {
include!("se_io.rs");

#[test]
fn burst_reads_decay_and_preserve_unconsumed_bytes() {
    let pick=std::env::var("CADDY_SE_EXPERIMENT_TLS_SLAB").unwrap_or_else(|_|String::from("4"));
    let budget:usize=pick.parse().unwrap();
    let mut b=DeframerVecBuffer::default();
    let bytes: Vec<u8> = (0..256*1024).map(|k|(k%251)as u8).collect();
    let mut src=bytes.as_slice();
    assert_eq!(b.read(&mut src,false).unwrap(),4096);
    assert_eq!(b.filled(),&bytes[..4096]);
    b.discard(3096);
    let next=b.read(&mut src,false).unwrap();
    assert_eq!(b.filled(),&bytes[3096..4096+next]);
    assert_eq!(next,if budget==0{4096}else{MAX_WIRE_SIZE-1000});
    b.discard(1000+next);
    let n=b.read(&mut src,false).unwrap();
    assert_eq!(n,if budget==0{4096}else{MAX_WIRE_SIZE});
    b.discard(n);
    for _ in 0..budget.max(1){
        let mut few=&b"abcdefghij"[..];
        assert_eq!(b.read(&mut few,false).unwrap(),10);
        assert_eq!(b.filled(),b"abcdefghij");
        b.discard(10);
    }
    assert_eq!(b.read(&mut src,false).unwrap(),4096);
}

#[test]
fn suspended_read_preserves_data_and_budget(){
    struct Pending;
    impl io::Read for Pending {
        fn read(&mut self,_:&mut [u8])->io::Result<usize>{Err(io::ErrorKind::WouldBlock.into())}
    }
    let mut b=DeframerVecBuffer::default();
    let mut r=io::repeat(109);
    let n=b.read(&mut r,false).unwrap();
    let left=b.se_burst_reads;
    assert_eq!(n,4096);
    let e=b.read(&mut Pending,false).unwrap_err();
    assert_eq!(e.kind(),io::ErrorKind::WouldBlock);
    assert_eq!(left,b.se_burst_reads);
    assert_eq!(b.filled(),vec![109;n].as_slice());
    b.discard(n);
    let mut e=&[][..];
    assert_eq!(b.read(&mut e,false).unwrap(),0);
}

#[test]
fn ordinary_bounds_are_preserved(){
    let mut b=DeframerVecBuffer::default();
    let mut data=io::repeat(5);
    while b.filled().len()<MAX_WIRE_SIZE{
        assert!(b.read(&mut data,false).unwrap()>0);
        assert!(b.filled().len()<=MAX_WIRE_SIZE);
    }
    assert!(b.read(&mut data,false).is_err());
    b.discard(MAX_WIRE_SIZE);
    assert_eq!(b.read(&mut data,true).unwrap(),4096);
    assert_eq!(b.se_burst_reads,0);
}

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
}
