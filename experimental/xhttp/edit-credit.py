from pathlib import Path
import sys,difflib
tree,out=map(Path,sys.argv[1:])
p=tree/'src/front.rs'
src=p.read_text(encoding="utf-8")
old="""    let mut connection = h2::server::Builder::new()
        .initial_connection_window_size(CONNECTION_WINDOW)
        .handshake(socket).await?;"""
new="""    // SETTINGS applies to every stream, before a request path is available.
    // Opt in only on the dedicated experimental XHTTP listener.
    static INITIAL: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| {
        std::env::var("CADDY_SE_EXPERIMENT_H2_INITIAL_CREDIT").as_deref() == Ok("256k")
    });
    let precredited = *INITIAL && matches!(scheduling, StreamScheduling::XhttpDuplexPacketDownload);
    let mut connection = front_builder(precredited).handshake(socket).await?;
    if precredited {
        static REPORTED: AtomicBool = AtomicBool::new(false);
        if !REPORTED.load(Ordering::Relaxed) && !REPORTED.swap(true, Ordering::Relaxed) {
            eprintln!("advertised 256 KiB initial HTTP/2 stream credit");
        }
    }"""
helper=r'''fn front_builder(precredited: bool) -> h2::server::Builder {
    let mut builder = h2::server::Builder::new();
    builder.initial_connection_window_size(CONNECTION_WINDOW);
    if precredited {
        builder.initial_window_size(256 * 1024);
    }
    builder
}

#[cfg(test)]
#[tokio::test]
async fn initial_stream_credit_is_advertised_only_when_enabled() {
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    for enabled in [false, true] {
        let (mut client, server) = tokio::io::duplex(4096);
        let task = tokio::spawn(async move {
            let _ = front_builder(enabled).handshake::<_, bytes::Bytes>(server).await;
        });
        client.write_all(PREFACE).await.unwrap();
        client.write_all(&[0,0,0,4,0,0,0,0,0]).await.unwrap();
        let mut header = [0u8; 9];
        client.read_exact(&mut header).await.unwrap();
        assert_eq!(&header[3..], &[4,0,0,0,0,0]);
        let len = u32::from_be_bytes([0,header[0],header[1],header[2]]) as usize;
        assert_eq!(len % 6, 0);
        let mut payload = vec![0u8; len];
        client.read_exact(&mut payload).await.unwrap();
        let settings: Vec<_> = payload.chunks_exact(6)
            .filter(|s| s[0] == 0 && s[1] == 4)
            .map(|s| u32::from_be_bytes(s[2..6].try_into().unwrap())).collect();
        assert!(settings.len() <= 1);
        assert_eq!(settings.first().copied().unwrap_or(65535), if enabled { 256 * 1024 } else { 65535 });
        task.await.unwrap();
    }
}

'''
assert src.count(old)==src.count('pub async fn serve(')==src.count('match *FRONT_WINDOW_256 {')==1
result=src.replace(old,new).replace('pub async fn serve(',helper+'pub async fn serve(').replace('match *FRONT_WINDOW_256 {','match if precredited { 0 } else { *FRONT_WINDOW_256 } {')
p.write_text(result,encoding="utf8",newline="\n")
out.write_text(''.join(difflib.unified_diff(src.splitlines(True),result.splitlines(True),'a/src/front.rs','b/src/front.rs')),encoding='utf8')
p=tree/'src/main.rs'
src=p.read_text(encoding="utf-8")
assert src.count("let standard = 65_535;")==src.count("let default = 65_535;")==1
result=src.replace("let standard = 65_535;",'''let standard = if matches!(scheduling, front::StreamScheduling::XhttpDuplexPacketDownload)
                    && std::env::var("CADDY_SE_EXPERIMENT_H2_INITIAL_CREDIT").as_deref() == Ok("256k")
                { 128 * 1024 } else { 65_535 };''').replace("let default = 65_535;",'''let default = if matches!(scheduling, front::StreamScheduling::XhttpDuplexPacketDownload)
                    && std::env::var("CADDY_SE_EXPERIMENT_H2_INITIAL_CREDIT").as_deref() == Ok("256k")
                { 256 * 1024 } else { 65_535 };''').replace('held_body.reserve_capacity(128 * 1024);','held_body.reserve_capacity(300 * 1024);')
assert 'held_body.reserve_capacity(300 * 1024)' in result
p.write_text(result,encoding="utf8",newline="\n")
with out.open("a",encoding="utf8",newline="\n") as file:
 file.writelines(difflib.unified_diff(src.splitlines(True),result.splitlines(True),'a/src/main.rs','b/src/main.rs'))
