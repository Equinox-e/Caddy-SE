"""Select the supported AWS-LC rustls provider for the opt-in frontend."""
from pathlib import Path
import hashlib
assert __debug__
def once(s,a,b):
 assert s.count(a)==1,(a,s.count(a))
 return s.replace(a,b)
p=Path("Cargo.toml")
s=p.read_text()
assert s.count('[patch.crates-io]')==1 and 'rustls = {' in s
s=once(s,'features = ["ring", "tls12"]','features = ["aws_lc_rs", "tls12"]')
s=once(s,'[dependencies]','''[dependencies]
rustls = { version = "=0.23.49", default-features = false, features = ["aws_lc_rs", "prefer-post-quantum", "std", "tls12"] }''')
s=once(s,'[patch.crates-io]','''[patch.crates-io]
aws-lc-rs = { path = "../vendor/aws-lc-rs-1.20.0" }
aws-lc-sys = { path = "../vendor/aws-lc-sys-0.48.0" }
cmake = { path = "../vendor/cmake-0.1.58" }
dunce = { path = "../vendor/dunce-1.0.5" }
pkg-config = { path = "../vendor/pkg-config-0.3.34" }
jobserver = { path = "../vendor/jobserver-0.1.32" }''')
p.write_bytes(s.encode())
p=Path('src/se_tls.rs')
s=p.read_text()
s=once(s,'// ring needs both AES and carry-less multiply for fast AES-GCM.', '// Preserve the established per-host TLS 1.3 cipher preference.')
s=once(s,'let mut provider = tokio_rustls::rustls::crypto::ring::default_provider();','''let mut provider = tokio_rustls::rustls::crypto::aws_lc_rs::default_provider();
    // Require support in this build while letting rustls negotiate normally.
    // Peers offering only the standard classical groups must still work.
    if !provider.kx_groups.iter().any(|g| g.name() == rustls::NamedGroup::X25519MLKEM768) {
        return Err("rustls provider is missing the configured hybrid group".into());
    }''')
p.write_bytes(s.encode())
for f in [p,Path("Cargo.toml"),Path("src/direct.rs"),Path("src/front.rs")]:
 print('hybrid',f,hashlib.sha256(f.read_bytes()).hexdigest())
