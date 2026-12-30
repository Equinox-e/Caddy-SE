"""Opt-in diagnostic build. Record negotiated group, suite and version only."""
import hashlib
from pathlib import Path
assert __debug__
p=Path("src/front.rs")
assert hashlib.sha256(p.read_bytes()).hexdigest()=="cb04d92ad26678c20e1434b4372ed6e614a84b02cdc6db6b149aead2831d8319"
s=p.read_text()
key="    Ok((socket, h2))"
assert s.count(key)==1
p.write_bytes(s.replace(key,'''    #[cfg(not(test))]
    static TRACE_KX: std::sync::LazyLock<bool> = std::sync::LazyLock::new(|| std::env::var("CADDY_SE_EXPERIMENT_H2_NEGOTIATED").is_ok_and(|v|v=="1"));
    #[cfg(not(test))]
    if h2 && *TRACE_KX {
        if let crate::se_tls::Wire::Secure(tls) = &socket.socket {
            let session = tls.get_ref().1;
            if let (Some(version), Some(group), Some(suite)) = (
                session.protocol_version(),
                session.negotiated_key_exchange_group(),
                session.negotiated_cipher_suite(),
            ) {
                eprintln!("SE_H2_NEGOTIATED {:?} {:?} {:?}",version,group.name(),suite.suite());
            }
        }
    }
''' + key).encode())
print('negotiated source',hashlib.sha256(p.read_bytes()).hexdigest())
