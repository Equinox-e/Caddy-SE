"""Adapt only the read reservation in a private, checksum-verified crate.
Keep all framing limits, parsing, protocol and cryptographic code intact.
This is never applied to a shared Cargo cache.
"""
import hashlib,tarfile,sys
from pathlib import Path
assert __debug__
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def single(s,a,b):
 assert s.count(a)==1,(a,s.count(a))
 return s.replace(a,b)
def apply_io(pkg,target):
 assert sha(pkg)=="4f50569e424c72a5b49c9f321ca3ecde65f8eb362d4e4c97d651575eb6bec11f"
 with tarfile.open(pkg)as archive:
  entry=archive.getmember("rustls-0.23.49/src/msgs/deframer/buffers.rs")
  assert entry.isfile() and entry.size<=150000
  data=archive.extractfile(entry).read()
 assert hashlib.sha256(data).hexdigest()=="48bb18eff4e5859ec56aba8910488a791457afabc79feba0b09375e11bcca459"
 s=data.decode()
 s=single(s,"    used: usize,\n}\n\nimpl DeframerVecBuffer","""    used: usize,
    // Number of small reads before returning an empty buffer to its default.
    #[cfg(feature = "std")]
    se_burst_reads: u8,
}

impl DeframerVecBuffer""")
 s=single(s,"        self.used += new_bytes;","""        if in_handshake {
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
        self.used += new_bytes;""")
 s=single(s,"""        let need_capacity = Ord::min(allow_max, self.used + READ_SIZE);
        if need_capacity > self.buf.len() {
            self.buf.resize(need_capacity, 0);""","""        // Reuse a single ordinary record buffer while data keeps arriving.
        // Never change how much is allowed for handshake or application data.
        let burst = !is_joining_hs && self.se_burst_reads != 0;
        let need_capacity = if burst {
            allow_max
        } else {
            Ord::min(allow_max, self.used + READ_SIZE)
        };
        if need_capacity > self.buf.len() {
            if burst {
                self.buf.reserve_exact(need_capacity - self.buf.len());
            }
            self.buf.resize(need_capacity, 0);""")
 assert s.count('if self.used >= allow_max {')==1
 assert s.count('const MAX_HANDSHAKE_SIZE: u32 = 0xffff;')==1
 assert s.count('false => MAX_WIRE_SIZE,')==1
 with target.open('xb') as f:f.write(s.encode())
 print("read reservation",sha(target))

p=Path("Cargo.toml")
assert sha(p)=="325000e3038d59d07d71ea05f695f175a4623cdc9c2b2d0c3bba1a8bc3b9dcca"
p.write_bytes(single(p.read_text(),"[patch.crates-io]",'[patch.crates-io]\nrustls = { path = "../vendor/rustls-0.23.49" }').encode())
pkg,=list(Path('../registry/registry/cache').glob('*/rustls-0.23.49.crate'))
apply_io(pkg,Path("se_io.rs"))

assert sha(Path("se_io.rs"))=="152a40cfe70cf0a4bfc0362f63992353340caff2b632a5b8f7e8e5fc6e8435ef"
with Path("io_test.rs").open('xb') as f:f.write(r'''#![allow(dead_code)]
extern crate alloc;
mod msgs {
    pub mod message { pub const MAX_WIRE_SIZE: usize=16_384+2048+5; }
}
mod admission {
include!("se_io.rs");

#[test]
fn burst_reads_decay_and_preserve_unconsumed_bytes() {
    let pick=std::env::var("CADDY_SE_EXPERIMENT_TLS_SLAB").unwrap();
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
}
'''.encode())

# Pass already assembled ciphertext slices to the socket in one call.
p=Path("src/se_tls.rs")
assert sha(p)=="cce2624c370cc47f9634eaa99a73d4730264ec01478375dc3c349c06b0e14e22"
s=p.read_text()
s=single(s,"    pub ahead:bytes::Bytes,","    pub ahead:bytes::Bytes,\n    pub gather:bool,")
s=single(s,'''    fn poll_flush(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        Pin::new(&mut self.socket).poll_flush(cx)''','''    fn is_write_vectored(&self)->bool {
        self.gather && self.socket.is_write_vectored()
    }
    fn poll_write_vectored(mut self:Pin<&mut Self>,cx:&mut Context<'_>,parts:&[IoSlice<'_>])->Poll<io::Result<usize>> {
        if self.gather && parts.len()>1 {
            return Pin::new(&mut self.socket).poll_write_vectored(cx,parts);
        }
        let first = parts.iter().find(|p|!p.is_empty()).map_or(&[][..],|p|&p[..]);
        Pin::new(&mut self.socket).poll_write(cx,first)
    }
    fn poll_flush(mut self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        Pin::new(&mut self.socket).poll_flush(cx)''')
s+=r'''
#[cfg(test)]
#[tokio::test(flavor="current_thread")]
async fn prefix_ciphertext_progress() {
    use tokio::io::{AsyncReadExt,AsyncWriteExt};
    use tokio::time::{timeout,Duration};
    timeout(Duration::from_secs(8),async{
        for gather in [false,true] {
            let l=tokio::net::TcpListener::bind(std::net::SocketAddr::from(([127,0,0,1],0))).await.unwrap();
            let socket=TcpStream::connect(l.local_addr().unwrap()).await.unwrap();
            let (mut reader,_)=l.accept().await.unwrap();
            let mut s=Prefix{socket,ahead:bytes::Bytes::new(),gather};
            let receive=tokio::spawn(async move {
                tokio::time::sleep(Duration::from_millis(8)).await;
                let mut got=Vec::new();
                reader.read_to_end(&mut got).await.unwrap();
                got
            });
            let expected:Vec<_>=(0..4_910_167usize).map(|k|((k*131+3)%251)as u8).collect();
            let mut parts:Vec<IoSlice<'_>>=expected.chunks(16333).flat_map(|x|[IoSlice::new(&[]),IoSlice::new(x)]).collect();
            let mut tail=&mut parts[..];
            while !tail.is_empty() {
                let sent=s.write_vectored(tail).await.unwrap();
                assert!(sent>0);
                IoSlice::advance_slices(&mut tail,sent);
            }
            s.shutdown().await.unwrap();
            assert_eq!(receive.await.unwrap(),expected);
        }
    }).await.unwrap()
}
'''
p.write_bytes(s.encode())
print("ciphertext writes",p,sha(p))
p=Path("src/lib.rs")
assert sha(p)=="dc6fcc32065dc122a53307794668575c6e7d9b852351a7fc382b6af8377ff72d"
s=p.read_text()
s=single(s,'se_tls::Prefix{socket,ahead}', 'se_tls::Prefix{socket,ahead,gather:false}')
s=single(s,'let Ok(Ok(s))=tokio::time::timeout','let Ok(Ok(mut s))=tokio::time::timeout')
s=single(s,'se_tls::Wire::Secure(Box::new(s))','''s.get_mut().0.gather=std::env::var("CADDY_SE_EXPERIMENT_TLS_WRITEV").is_ok_and(|v|v=="1");
                    se_tls::Wire::Secure(Box::new(s))''')
p.write_bytes(s.encode())
print("ciphertext writes",p,sha(p))
