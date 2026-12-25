#!/bin/sh
set -eu
probe=
if [ "$#" = 3 ] && [ "$1" = --profile ]; then
    probe=$(realpath -- "$2")
    shift 2
fi
test "$#" = 1 || { printf 'usage: sh build-read-buffer.sh [--profile SYNTHETIC_PROBE] OUTPUT\n' >&2; exit 2; }
output=$1
case "$output" in /*) ;; *) output="$PWD/$output" ;; esac
package=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
cargo_home=${CARGO_HOME:-"$HOME/.cargo"}
version=0.4.21
set -- "$cargo_home"/registry/src/*/h2-"$version"
if [ "$#" != 1 ] || [ ! -d "$1" ]; then
    (cd "$package" && cargo fetch --locked --target "$(rustc -vV | sed -n 's/^host: //p')")
    set -- "$cargo_home"/registry/src/*/h2-"$version"
fi
test "$#" = 1 && test -d "$1"

work=$(mktemp -d "${TMPDIR:-/tmp}/caddy-se-h2-read.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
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
export CARGO_TARGET_DIR="$work/target"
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
    cargo update -p tokio --offline
fi
cargo update -p h2 --offline
CADDY_SE_EXPERIMENT_HPACK_LOCAL_RAW=1 cargo test --release --locked --offline literal_request_roundtrip -- --nocapture
CADDY_SE_EXPERIMENT_XHTTP_FRONT_QUEUED_PAIR=2 cargo test --release --locked --offline contiguous_front_data_preserves_partial_writes_and_trailers -- --nocapture
CADDY_SE_EXPERIMENT_H2_INITIAL_CREDIT=256k CADDY_SE_EXPERIMENT_XHTTP_FRONT_QUEUED_PAIR=2 cargo test --release --locked --offline direct_backend_can_reply_while_the_upload_is_open -- --nocapture
CADDY_SE_EXPERIMENT_H2_SKIP_EMPTY_SEND_QUEUE=0 CADDY_SE_EXPERIMENT_H2_LAZY_WRITE_RECLAIM=0 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline
CADDY_SE_EXPERIMENT_H2_SKIP_EMPTY_SEND_QUEUE=0 CADDY_SE_EXPERIMENT_H2_LAZY_WRITE_RECLAIM=1 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline
CADDY_SE_EXPERIMENT_H2_SKIP_EMPTY_SEND_QUEUE=1 CADDY_SE_EXPERIMENT_H2_LAZY_WRITE_RECLAIM=0 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline
CADDY_SE_EXPERIMENT_H2_CANCEL_TAIL_TIMER=0 CADDY_SE_EXPERIMENT_HPACK_LOCAL_RAW=1 CADDY_SE_EXPERIMENT_H2_SKIP_EMPTY_SEND_QUEUE=1 CADDY_SE_EXPERIMENT_H2_LAZY_WRITE_RECLAIM=1 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline
CADDY_SE_EXPERIMENT_XHTTP_INLINE_META=1 CADDY_SE_EXPERIMENT_XHTTP_BATCH_POST=1 CADDY_SE_EXPERIMENT_HPACK_PAIR=1 CADDY_SE_EXPERIMENT_XHTTP_TWO_DATA=1 CADDY_SE_EXPERIMENT_XHTTP_ARM_UPLOAD=1 CADDY_SE_EXPERIMENT_H2_CANCEL_TAIL_TIMER=1 CADDY_SE_EXPERIMENT_HPACK_LOCAL_RAW=1 CADDY_SE_EXPERIMENT_H2_SKIP_EMPTY_SEND_QUEUE=1 CADDY_SE_EXPERIMENT_H2_LAZY_WRITE_RECLAIM=1 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline
CADDY_SE_EXPERIMENT_H2_DIRECT_HEADERS=0 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline small_and_continued_headers_share_the_hpack_table
CADDY_SE_EXPERIMENT_XHTTP_BATCH_END=0 CADDY_SE_EXPERIMENT_XHTTP_INLINE_ORIGIN=0 CADDY_SE_EXPERIMENT_PACKET_H1_INLINE=0 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline direct_backend_can_reply_while_the_upload_is_open
CADDY_SE_EXPERIMENT_XHTTP_ARM_ORIGIN_RESPONSE=1 CADDY_SE_EXPERIMENT_XHTTP_MERGE_LEASE_WRITE=1 CADDY_SE_EXPERIMENT_XHTTP_SHARED_ORIGIN_LEASE=1 CADDY_SE_EXPERIMENT_XHTTP_LEASE_WRITE_ONLY=1 CADDY_SE_EXPERIMENT_UPSTREAM_FLUSH=1 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline inline_origin_returns_to_background_when_a_peer_is_reused -- --nocapture
CADDY_SE_EXPERIMENT_XHTTP_READY_UPLOAD_PAIR=1 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline direct_backend_can_reply_while_the_upload_is_open
CADDY_SE_EXPERIMENT_XHTTP_INLINE_META=1 CADDY_SE_EXPERIMENT_XHTTP_BATCH_POST=1 CADDY_SE_EXPERIMENT_HPACK_PAIR=1 CADDY_SE_EXPERIMENT_XHTTP_TWO_DATA=1 CADDY_SE_EXPERIMENT_XHTTP_ARM_UPLOAD=1 CADDY_SE_EXPERIMENT_XHTTP_READY_UPLOAD_PAIR=2 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline direct_backend_can_reply_while_the_upload_is_open
CADDY_SE_EXPERIMENT_XHTTP_INLINE_META=1 CADDY_SE_EXPERIMENT_XHTTP_BATCH_POST=1 CADDY_SE_EXPERIMENT_HPACK_PAIR=1 CADDY_SE_EXPERIMENT_XHTTP_TWO_DATA=1 CADDY_SE_EXPERIMENT_XHTTP_ARM_UPLOAD=1 CADDY_SE_EXPERIMENT_XHTTP_FRONT_WINDOW_256=1 CADDY_SE_EXPERIMENT_XHTTP_READY_UPLOAD_PAIR=2 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline direct_backend_can_reply_while_the_upload_is_open
CADDY_SE_EXPERIMENT_XHTTP_INLINE_META=1 CADDY_SE_EXPERIMENT_XHTTP_BATCH_POST=1 CADDY_SE_EXPERIMENT_HPACK_PAIR=1 CADDY_SE_EXPERIMENT_XHTTP_TWO_DATA=1 CADDY_SE_EXPERIMENT_XHTTP_ARM_UPLOAD=1 CADDY_SE_EXPERIMENT_XHTTP_FRONT_WINDOW_256=2 CADDY_SE_EXPERIMENT_XHTTP_READY_UPLOAD_PAIR=2 CADDY_SE_EXPERIMENT_PACKET_H1=0 cargo test --release --locked --offline direct_backend_can_reply_while_the_upload_is_open
cargo test --release --locked --offline inline_meta_cost -- --nocapture
CADDY_SE_EXPERIMENT_XHTTP_INLINE_META=1 cargo test --release --locked --offline direct_backend_can_reply_while_the_upload_is_open -- --nocapture
if [ "${SE_BUILD_EMBED:-0}" = 1 ]; then
    cp "$package/se_tls.rs" "$work/src/se_tls.rs"
    cp "$package/embed.rs" "$work/src/embed.rs"
    cp "$package/embed.py" "$work/embed.py"
    if [ -z "$probe" ]; then
        python3 embed.py
        cargo build --lib --release --locked --offline --features se-tls
        cp -- target/release/libse_xhttp.a "$output"
        exit 0
    fi
fi
if [ -n "$probe" ]; then
    cp -- "$package/build-profiled.sh" "$work/"
    CADDY_SE_EXPERIMENT_ADAPTIVE_RESPONSE_PRIORITY=1 sh "$work/build-profiled.sh" "$probe" "$output"
else
    cargo build --release --locked --offline
    cp -- target/release/caddy-se-h2c-stream-router "$output"
fi
