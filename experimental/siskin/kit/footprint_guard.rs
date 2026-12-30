#[test]
#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
fn compact_stream_and_accept_loop() {
    // The pinned Rust version is part of the footprint contract. Measure
    // the futures by type. The test never constructs an invalid request.
    fn stream<A,B,C,D,E,F,G,H,I,J,K,L,T: std::future::Future>(
        _: impl FnOnce(A,B,C,D,E,F,G,H,I,J,K,L) -> T
    ) -> usize { std::mem::size_of::<T>() }
    fn accept<A,B,C,D,E,T: std::future::Future>(
        _: impl FnOnce(A,B,C,D,E) -> T
    ) -> usize { std::mem::size_of::<T>() }
    let per_stream = stream(serve_stream);
    let per_connection = accept(serve);
    assert!(per_stream <= 768, "stream occupies {per_stream} bytes");
    assert!(per_connection <= 8192, "connection occupies {per_connection} bytes");
}
