from pathlib import Path
import hashlib
assert __debug__
p=Path("src/site.rs")
def sha():return hashlib.sha256(p.read_bytes()).hexdigest()
assert sha()=="e4b3ff681449f926caa28c9dfcf40c5dab7bc594607f35c2414d8e1f899e6753"
s=p.read_text()
needle="    fn flush(&mut self)->io::Result<()>{Ok(())}"
assert s.count(needle)==1
p.write_bytes((s.replace(needle,r'''    // Only records already encrypted and queued by the TLS library are
    // gathered. No extra reads, delay, or reordering. A short write is
    // returned verbatim so the TLS library advances its own byte cursor.
    fn write_vectored(&mut self, parts:&[io::IoSlice<'_>])->io::Result<usize>{
        if let [only]=parts{return self.write(only)}
        let mut vecs=[libc::iovec{iov_base:std::ptr::null_mut(),iov_len:0};16];
        let mut n=0;
        for data in parts.iter().filter(|s|!s.is_empty()).take(vecs.len()){
            vecs[n]=libc::iovec{iov_base:data.as_ptr().cast_mut().cast(),iov_len:data.len()};
            n+=1;
        }
        if n==0{return Ok(0)}
        // SAFETY: null name/control with zero sizes is valid for sendmsg
        // on a connected Unix stream. Both the array and the immutable
        // plaintext-free buffers outlive this nonblocking call.
        let mut head:libc::msghdr=unsafe{std::mem::zeroed()};
        head.msg_iov=vecs.as_mut_ptr();
        head.msg_iovlen=n as _;
        retry(||unsafe{libc::sendmsg(self.0,&head,libc::MSG_DONTWAIT|libc::MSG_NOSIGNAL)})
    }
'''+needle)+r'''
#[cfg(test)]
mod transport_tests{
    use super::*;
    use std::os::unix::net::UnixStream;
    use std::os::fd::AsRawFd;
    use std::io::IoSlice;

    #[test]
    fn gathers_a_bounded_prefix_and_ignores_empty_slices(){
        let (tx,mut rx)=UnixStream::pair().unwrap();
        rx.set_nonblocking(true).unwrap();
        let mut sink=Transport(tx.as_raw_fd());
        let data:Vec<u8>=(1..=49).collect();
        let mut parts:Vec<IoSlice<'_>>=Vec::new();
        parts.push(IoSlice::new(&[]));
        for x in data.chunks(2){
            parts.push(IoSlice::new(x));
            parts.push(IoSlice::new(&[]));
        }
        assert_eq!(sink.write_vectored(&[]).unwrap(),0);
        assert_eq!(sink.write_vectored(&[IoSlice::new(&[]);3]).unwrap(),0);
        let mut left=&mut parts[..];
        let mut pos=0;
        while pos<data.len(){
            let wrote=sink.write_vectored(left).unwrap();
            assert!(wrote>0 && wrote<=32);
            IoSlice::advance_slices(&mut left,wrote);
            pos+=wrote;
        }
        let mut actual=[0;49];
        rx.read_exact(&mut actual).unwrap();
        assert_eq!(actual.as_slice(),&data);
        assert_eq!(rx.read(&mut actual).unwrap_err().kind(),io::ErrorKind::WouldBlock);
    }

    #[test]
    fn resumes_after_backpressure_without_losing_or_duplicating_bytes(){
        let (tx,mut rx)=UnixStream::pair().unwrap();
        rx.set_nonblocking(true).unwrap();
        let mut sink=Transport(tx.as_raw_fd());
        let sock=tx.as_raw_fd();
        let small:libc::c_int=4096;
        assert_eq!(unsafe{libc::setsockopt(sock,libc::SOL_SOCKET,libc::SO_SNDBUF,
            (&small as *const libc::c_int).cast(),std::mem::size_of_val(&small) as _)},0);
        let data:Vec<u8>=(0..1_002_159).map(|i|(i%251) as u8).collect();
        let mut parts=data.chunks(7319).map(IoSlice::new).collect::<Vec<_>>();
        let mut pending=&mut parts[..];
        let mut received=Vec::new();
        let mut again=0;
        let mut tmp=[0;4819];
        while !pending.is_empty(){
            match sink.write_vectored(pending){
                Ok(k)=>{
                    assert!(k>0);
                    IoSlice::advance_slices(&mut pending,k)
                }
                Err(e) if e.kind()==io::ErrorKind::WouldBlock=>{
                    again+=1;
                    let k=rx.read(&mut tmp).unwrap();
                    assert!(k>0);
                    received.extend_from_slice(&tmp[..k]);
                }
                Err(e)=>panic!("{e}"),
            }
        }
        tx.shutdown(std::net::Shutdown::Write).unwrap();
        rx.read_to_end(&mut received).unwrap();
        assert!(again>10);
        assert_eq!(received.len(),data.len());
        assert_eq!(received,data);
    }

    #[test]
    fn failed_peer_write_is_an_error_and_never_raises_sigpipe(){
        let (tx,rx)=UnixStream::pair().unwrap();
        drop(rx);
        let mut sink=Transport(tx.as_raw_fd());
        assert!(sink.write_vectored(&[IoSlice::new(b"first"),IoSlice::new(b"tail")]).is_err());
    }
}
''').encode())
print("gust",p,sha())
