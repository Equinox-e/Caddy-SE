#!/bin/sh
# Continue in the working directory after build-origin.sh
set -eu
code=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
test -d unit && test -d registry && test -f join.a
test -z "$(find unit -type l -print -quit)"
for name in uds.a spool.a uds spool; do test ! -e "$name" && test ! -L "$name"; done
test "$(rustc --version|cut -d' ' -f2)" = 1.85.1
test "$(rustc -vV|sed -n 's/^host: //p')" = x86_64-unknown-linux-gnu
test "$(sha256sum join.a | cut -d' ' -f1)" = 57a16d70248bb4993c7caf82f0ef8904e675a210c2a4e47bd3490b1027295b21
export CARGO_HOME="$PWD/registry" CARGO_TARGET_DIR="$PWD/target" CARGO_BUILD_JOBS=4 CARGO_NET_OFFLINE=true
cp -a unit uds
(
 cd uds
 python3 "$code/compile.rs.py"
 echo "6881e7ae823c9552fd15f968b1183cd1c130b03cb4e7004ea0f53ac00e61508b  src/direct.rs" | sha256sum -c
 cargo build --lib --release --locked --offline --features se-tls
 cp ../target/release/libse_xhttp.a ../uds.a
)
cp -a uds spool
(
 cd spool
 python3 "$code/fixtures.py"
 python3 "$code/spool.py"
 cat "$code/spool_tests.rs" >>src/direct.rs
 printf '\n' >>src/direct.rs
 sha256sum -c <<'HASHES'
cfc0abac25ff3f2a246c1c2679574de61a69b2cb4ff8cb0bf47c4b0782a69563  src/direct.rs
dc6fcc32065dc122a53307794668575c6e7d9b852351a7fc382b6af8377ff72d  src/lib.rs
e1e01b1070666c0b8a4aafaebbe6508138c5af984a44bca12f53186f6ed1bcb2  h2/src/codec/framed_write.rs
HASHES
 cargo build --lib --release --locked --offline --features se-tls
 cp ../target/release/libse_xhttp.a ../spool.a
 export CADDY_SE_EXPERIMENT_XHTTP_READY_FRAMES=8
 export CADDY_SE_EXPERIMENT_H2_ORIGIN_JOIN_32=1
 export CADDY_SE_EXPERIMENT_XHTTP_INITIAL_KIB=512
 export CADDY_SE_EXPERIMENT_ORIGIN_RUN=1
 cargo test --lib --release --locked --offline --features se-tls -- --test-threads=1
 CADDY_SE_EXPERIMENT_H2_ORIGIN_JOIN_32=0 cargo test --lib --release --locked --offline --features se-tls -- --test-threads=1
)
for name in uds spool;do
 echo "$(cat "$code/$name.sha256")  $name.a" | sha256sum -c
done
