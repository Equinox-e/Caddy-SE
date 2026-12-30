#!/bin/sh
# Run in a new, empty build directory. Input is a clean git checkout.
set -eu
test "$#" = 1 || { echo 'usage: sh build-origin.sh /path/to/clean/checkout';exit 2; }
code=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo=$(CDPATH='' cd -- "$1" && pwd)
test -z "$(ls -A .)"
test "$(git -C "$repo" rev-parse HEAD)" = ce16cbc069a9f5769a71b2b97122c38f142c6ae7
test "$(rustc -vV|sed -n 's/^host: //p')" = x86_64-unknown-linux-gnu
test "$(rustc --version|cut -d' ' -f2)" = 1.85.1
export CARGO_HOME="$PWD/registry" CARGO_TARGET_DIR="$PWD/target" CARGO_BUILD_JOBS=4
mkdir package
python3 "$code/origin-pack.py" "$repo/experimental/xhttp" "$PWD"
cmp "$code/origin-inputs.json" "$PWD/origin-inputs.json"
tar -xf origin-kit.tar -C package
(cd package; cargo fetch --locked --target x86_64-unknown-linux-gnu)
export CARGO_NET_OFFLINE=true
package=$PWD/package
work=$PWD/unit
cargo_home=$CARGO_HOME
set -- "$cargo_home"/registry/src/*/h2-0.4.21
test "$#" = "1" && test -d "$1"
test ! -e "$work"
mkdir "$work"
export CADDY_SE_EXPERIMENT_XHTTP_FRONT_WINDOW_256=2
export CADDY_SE_EXPERIMENT_XHTTP_READY_UPLOAD_PAIR=2
export CADDY_SE_EXPERIMENT_XHTTP_ORIGIN_WINDOW_256=1
export CADDY_SE_EXPERIMENT_XHTTP_CONTIGUOUS_ORIGIN_DATA=1
export CADDY_SE_EXPERIMENT_XHTTP_BATCH_END=144
export CADDY_SE_EXPERIMENT_XHTTP_WIDE=1
export CADDY_SE_EXPERIMENT_XHTTP_PAIR_TURN=0
export CADDY_SE_EXPERIMENT_HPACK_LOCAL_RAW=1
export CADDY_SE_EXPERIMENT_XHTTP_PAIR_H1=0
export CADDY_SE_EXPERIMENT_HPACK_OUTPUT=1
export CADDY_SE_EXPERIMENT_XHTTP_DEDICATED_GET=1
export CADDY_SE_EXPERIMENT_XHTTP_MIXED_RESPONSE_WAKE=1
export CADDY_SE_EXPERIMENT_H2_SKIP_EMPTY_SEND_QUEUE=1
export CADDY_SE_EXPERIMENT_H2_LAZY_WRITE_RECLAIM=1
export CADDY_SE_EXPERIMENT_H2_CANCEL_TAIL_TIMER=1
export CADDY_SE_EXPERIMENT_XHTTP_LEASE_WRITE_ONLY=1
export CADDY_SE_EXPERIMENT_XHTTP_MIXED_NORMAL_WAKE=1
export CADDY_SE_EXPERIMENT_XHTTP_INLINE_ORIGIN=1
export CADDY_SE_EXPERIMENT_H2_DIRECT_HEADERS=1
export CADDY_SE_EXPERIMENT_FRONT_WRITE_PASS=1
export CADDY_SE_EXPERIMENT_XHTTP_RESPONSE_DATA_WAKE=1
export CADDY_SE_EXPERIMENT_TAGGED_RESPONSE_PRIORITY=1
export CADDY_SE_EXPERIMENT_XHTTP_PEERS=2
export CADDY_SE_EXPERIMENT_BATCH_ORIGIN_CREDIT=2
export CADDY_SE_EXPERIMENT_BATCH_FRONT_CREDIT=1
export CADDY_SE_EXPERIMENT_PACKET_H1=3
export CADDY_SE_EXPERIMENT_PACKET_H1_INLINE=1
export CADDY_SE_EXPERIMENT_UPSTREAM_FLUSH=1
export CADDY_SE_STREAM_WRITES_POLL=on
export CADDY_SE_EXPERIMENT_STREAM_WINDOW=1
export CADDY_SE_PROMOTE_STREAM_WINDOW=on
export CADDY_SE_PROFILE_STREAM_ONE=on
export CADDY_SE_PROFILE_MIXED_XHTTP=on
export CADDY_SE_PROFILE_JOIN_XHTTP_STREAMS=on
export CADDY_SE_STREAM_SEND=on
export CADDY_SE_READ_RECLAIM=on
export CADDY_SE_REQUEST_BATCH=on
export CADDY_SE_RESPONSE_BATCH=on
export CADDY_SE_SOCKET_WRITE=on
export CADDY_SE_RECEIVE_CREDIT=on
export CADDY_SE_PROFILE_INLINE_STREAMS=xhttp-duplex-packet-download
export CADDY_SE_PROFILE_EAGER_XHTTP_UPLOAD=on
export CADDY_SE_PROFILE_COALESCE_PACKETS=on
cp -R -- "$1" "$work/h2"
(cd "$work" && patch -p1 --fuzz=0 < "$package/h2-hpack-output.patch")
if [ "${CADDY_SE_PROFILE_HPACK_TESTS:-off}" = on ]; then
    (cd "$work/h2" && CARGO_TARGET_DIR="$work/hpack-target" cargo test --release --locked --lib hpack::huffman)
    (cd "$work/h2" && CARGO_TARGET_DIR="$work/hpack-target" cargo test --release --locked --lib output_reservation_timing -- --ignored --nocapture)
fi
cp -R -- "$package/src" "$package/Cargo.toml" "$package/Cargo.lock" "$work/"
codec="$work/h2/src/codec/mod.rs"
awk '
    /^[[:space:]]*\.new_read\(framed_write\);$/ {
        print "            .new_codec();"
        print "        let delimited = tokio_util::codec::FramedRead::with_capacity("
        print "            framed_write, delimited, 32 * 1024,"
        print "        );"
        replacements++
        next
    }
    { print }
    END { if (replacements != 1) exit 1 }
' "$codec" > "$codec.new"
mv -- "$codec.new" "$codec"
printf '\n[patch.crates-io]\nh2 = { path = "h2" }\n' >> "$work/Cargo.toml"

cd "$work"

if [ "${CADDY_SE_READ_RECLAIM:-off}" = on ]; then
    patch -p1 --fuzz=0 < "$package/h2-read-reclaim.patch"
fi
if [ "${CADDY_SE_RESPONSE_BATCH:-off}" = on ]; then
    if [ "${CADDY_SE_BODYLESS_HEADERS:-off}" = on ]; then
        printf '%s\n' 'The response batching and bodyless headers patches both replace the response writer.' >&2
        exit 2
    fi
    patch -p1 --fuzz=0 < "$package/h2-complete-response.patch"
fi
if [ "${CADDY_SE_BODYLESS_HEADERS:-off}" = on ]; then
    patch -p1 --fuzz=0 < "$package/h2-bodyless-headers.patch"
fi
if [ "${CADDY_SE_REQUEST_BATCH:-off}" = on ]; then
    if [ "${CADDY_SE_BODYLESS_HEADERS:-off}" = on ]; then
        printf '%s\n' 'The request batching and bodyless headers patches both replace the request writer.' >&2
        exit 2
    fi
    patch -p1 --fuzz=0 < "$package/h2-complete-request.patch"
fi
if [ "${CADDY_SE_RECEIVE_CREDIT:-off}" = on ]; then
    patch -p1 --fuzz=0 < "$package/h2-receive-credit.patch"
fi
if [ "${CADDY_SE_SOCKET_WRITE:-off}" = on ]; then
    patch -p1 --fuzz=0 < "$package/h2-socket-write.patch"
fi
if [ "${CADDY_SE_STREAM_SEND:-off}" = on ]; then
    patch -p1 --fuzz=0 < "$package/h2-reserved-send.patch"
fi
if [ "${CADDY_SE_STREAM_WINDOW_128K:-off}" = on ]; then
    patch -p1 --fuzz=0 < "$package/h2-stream-window.patch"
fi
if [ "${CADDY_SE_PROMOTE_STREAM_WINDOW:-off}" = on ]; then
    patch -p1 --fuzz=0 < "$package/h2-promote-stream-window.patch"
fi
if [ "${CADDY_SE_STREAM_WRITES_POLL:-off}" = on ]; then
    set -- "$cargo_home"/registry/src/*/tokio-1.54.1
    test "$#" = 1 && test -d "$1"
    cp -R -- "$1" "$work/tokio"
    printf 'tokio = { path = "tokio" }\n' >> "$work/Cargo.toml"
    patch -p1 --fuzz=0 < "$package/h2-poll-stream-writes.patch"
    patch -p1 --fuzz=0 < "$package/dedicated-get.patch"
    patch -p1 --fuzz=0 < "$package/yield-download.patch"
    patch -p1 --fuzz=0 < "$package/mixed-response-wake.patch"
    patch -p1 --fuzz=0 < "$package/mixed-normal-wake.patch"
    patch -p1 --fuzz=0 < "$package/lazy-write-reclaim-core.patch"
    patch -p1 --fuzz=0 < "$package/idle-write-queue.patch"
    patch -p1 --fuzz=0 < "$package/paired-send-queue-fixture.patch"
    patch -p1 --fuzz=0 < "$package/cancel-tail-timer.patch"
    patch -p1 --fuzz=0 < "$package/lease-write-only.patch"
    python3 "$package/edit-packet-yield.py" "$work" "$work/packet-yield.patch"
    python3 "$package/edit-origin-contiguous.py" "$work" "$work/origin-contiguous.patch"
    python3 "$package/edit-origin-window.py" "$work" "$work/origin-window.patch"
    python3 "$package/edit-origin-ready-pair.py" "$work" "$work/origin-ready-pair.patch"
    python3 "$package/edit-origin-ready-single-poll.py" "$work" "$work/origin-ready-single-poll.patch"
    python3 "$package/edit-front-window.py" "$work" "$work/front-window.patch"
    python3 "$package/edit-front-window-after-data.py" "$work" "$work/front-window-after-data.patch"
    python3 "$package/edit-arm-origin-response.py" "$work" "$work/arm-origin-response.patch"
    python3 "$package/edit-merge-lease-write.py" "$work" "$work/merge-lease-write.patch"
    python3 "$package/edit-shared-origin-lease.py" "$work" "$work/shared-origin-lease.patch"
    python3 "$package/edit-front-queued.py" "$work" "$work/front-queued.patch"
    python3 "$package/edit-guard.py" "$work" "$work/guard.patch"
    python3 "$package/edit-credit.py" "$work" "$work/credit.patch"
    python3 "$package/edit-first.py" "$work" "$work/first.patch"
    python3 "$package/edit-headers.py" "$work" "$work/headers.patch"
    python3 "$package/edit-arm-upload.py" "$work" "$work/arm-upload.patch"
    python3 "$package/edit-two-data.py" "$work" "$work/two-data.patch"
    python3 "$package/edit-batch.py" "$work" "$work/batch.patch"
    python3 "$package/edit-meta.py" "$work" "$work/meta.patch"
    python3 "$package/edit-h1pair.py" "$work" "$work/h1pair.patch"
fi
cp "$package/se_tls.rs" "$work/src/se_tls.rs"
cp "$package/embed.rs" "$work/src/embed.rs"
cp "$package/embed.py" "$work/embed.py"
python3 embed.py
cp src/direct.rs direct.orig
cp src/lib.rs lib.orig
cp h2/src/codec/framed_write.rs framed_write.orig
tar -czf ../generated.tgz src/direct.rs src/lib.rs src/front.rs src/se_tls.rs src/embed.rs src/main.rs h2/src/codec/framed_write.rs h2/src/codec/mod.rs h2/src/proto/streams/prioritize.rs h2/src/client.rs Cargo.toml
sha256sum ../generated.tgz src/lib.rs src/direct.rs

cargo update -p tokio --offline
cargo update -p h2 --offline
python3 "$code/origin-join.py"
cp "$code/lat-io.rs" src/origin_io.rs
python3 "$code/lat-io.py"
cargo build --lib --release --locked --offline --features se-tls
cd ..
mkdir checkjoin
cp -R unit/src checkjoin/src
cp unit/Cargo.lock checkjoin/
mkdir -p checkjoin/h2/src/hpack/huffman
cp unit/h2/src/hpack/huffman/table.rs checkjoin/h2/src/hpack/huffman/table.rs
python3 - <<'PY'
from pathlib import Path
src=Path('unit/Cargo.toml').read_text().partition('[lib]')[0]
assert src.count('path = "')==2
Path('checkjoin/Cargo.toml').write_text(src.replace('path = "', 'path = "../unit/'))
p=Path('checkjoin/src/front.rs')
s=p.read_text()
assert s.count('socket: crate::se_tls::Wire')==2 and s.count('Arc<crate::ConnectionRouter>')==2
p.write_text(s.replace('socket: crate::se_tls::Wire','socket: TcpStream').replace('Arc<crate::ConnectionRouter>','Arc<Router>'))
p=Path('checkjoin/src/lib.rs')
assert b'mod origin_io;' in p.read_bytes()
p.unlink()
PY
cat "$code/origin-join-tests.rs" "$code/lat-io-tests.rs" >>checkjoin/src/main.rs

(cd checkjoin; cargo test --release --locked --offline --bin caddy-se-h2c-stream-router --features se-tls -- --test-threads=1)
cp target/release/libse_xhttp.a ./join.a
sha256sum join.a > join.a.sha256
cat join.a.sha256
