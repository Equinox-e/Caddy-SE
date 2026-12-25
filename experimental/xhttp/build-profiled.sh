#!/bin/sh
set -eu
test "$#" = 2 || { printf 'usage: sh build-profiled.sh SYNTHETIC_PROBE OUTPUT\n' >&2; exit 2; }
probe=$(realpath -- "$1")
output=$2
case "$output" in /*) ;; *) output="$PWD/$output" ;; esac
test -x "$probe"
target=$(rustc -vV | sed -n 's/^host: //p')
profdata="$(rustc --print sysroot)/lib/rustlib/$target/bin/llvm-profdata"
test -x "$profdata" || { printf 'Install the matching llvm-tools-preview Rust component.\n' >&2; exit 2; }

work=$(mktemp -d "${TMPDIR:-/tmp}/caddy-se-pgo.XXXXXXXX")
origin_pid=
router_pid=
cleanup() {
    if [ -n "$router_pid" ]; then kill "$router_pid" 2>/dev/null || :; fi
    if [ -n "$origin_pid" ]; then kill "$origin_pid" 2>/dev/null || :; fi
    rm -rf -- "$work"
}
trap cleanup EXIT
cd "$(dirname -- "$0")"
mkdir "$work/raw"
export CARGO_TARGET_DIR="$work/target"
RUSTFLAGS="-Cprofile-generate=$work/raw" cargo build --release --locked --offline --features profile-run

for headers in 0 1; do
    "$probe" -fixture 127.0.0.1:7664 &
    origin_pid=$!
    profile_seconds=27
    if [ "${CADDY_SE_PROFILE_STREAM_ONE:-off}" = on ]; then
        profile_seconds=43
    fi
    if [ "${CADDY_SE_PROFILE_MIXED_XHTTP:-off}" = on ]; then
        profile_seconds=$((profile_seconds + 17))
    fi
    CADDY_SE_EXPERIMENT_XHTTP_ARM_ORIGIN_RESPONSE=1 CADDY_SE_EXPERIMENT_XHTTP_MERGE_LEASE_WRITE=0 CADDY_SE_EXPERIMENT_XHTTP_SHARED_ORIGIN_LEASE=1 CADDY_SE_EXPERIMENT_XHTTP_FRONT_WINDOW_256=1 CADDY_SE_EXPERIMENT_H2_INITIAL_CREDIT=256k CADDY_SE_EXPERIMENT_XHTTP_GET_FIRST=1 CADDY_SE_EXPERIMENT_XHTTP_GET_HEADERS=0 CADDY_SE_EXPERIMENT_XHTTP_ARM_UPLOAD=1 CADDY_SE_EXPERIMENT_XHTTP_TWO_DATA=1 CADDY_SE_EXPERIMENT_XHTTP_INLINE_META="$headers" CADDY_SE_EXPERIMENT_XHTTP_BATCH_POST="$headers" CADDY_SE_EXPERIMENT_HPACK_PAIR="$headers" CADDY_SE_EXPERIMENT_XHTTP_FRONT_QUEUED_PAIR=2 CADDY_SE_EXPERIMENT_ADAPTIVE_RESPONSE_PRIORITY=2 CADDY_SE_PROFILE_SECS="$profile_seconds" LLVM_PROFILE_FILE="$work/raw/%p-%m.profraw" \
        "$CARGO_TARGET_DIR/release/caddy-se-h2c-stream-router" \
        -listen 127.0.0.1:7662 -grpc 127.0.0.1:7664 -xhttp 127.0.0.1:7664 \
        -fallback 127.0.0.1:7664 -grpc-prefix /grpc/ -xhttp-path /transport.js \
        -direct-h2 on -direct-front on \
        -inline-streams "${CADDY_SE_PROFILE_INLINE_STREAMS:-on}" \
        -join-xhttp-streams "${CADDY_SE_PROFILE_JOIN_XHTTP_STREAMS:-off}" \
        -eager-xhttp-upload "${CADDY_SE_PROFILE_EAGER_XHTTP_UPLOAD:-off}" \
        -coalesce-packets "${CADDY_SE_PROFILE_COALESCE_PACKETS:-off}" &
    router_pid=$!
    sleep 1
    kill -0 "$origin_pid"
    kill -0 "$router_pid"
    "$probe" -proxy 127.0.0.1:7662 -rate 24 -seconds 12 -xhttp-only
    "$probe" -proxy 127.0.0.1:7662 -rate 12 -seconds 10
    if [ "${CADDY_SE_PROFILE_STREAM_ONE:-off}" = on ]; then
        "$probe" -proxy 127.0.0.1:7662 -stream-one -rate 24 -seconds 16
    fi
    if [ "${CADDY_SE_PROFILE_MIXED_XHTTP:-off}" = on ]; then
        "$probe" -proxy 127.0.0.1:7662 -stream-one -mixed-packets -rate 24 -seconds 16
    fi
    wait "$router_pid"
    router_pid=
    kill "$origin_pid"
    wait "$origin_pid" 2>/dev/null || :
    origin_pid=
done

"$profdata" merge -o "$work/merged.profdata" "$work/raw"
"$profdata" show "$work/merged.profdata"
if [ "${SE_BUILD_EMBED:-0}" = 1 ]; then
    python3 embed.py
    RUSTFLAGS="-Cprofile-use=$work/merged.profdata" cargo build --lib --release --locked --offline --features profile-run,se-tls
    cp -- "$CARGO_TARGET_DIR/release/libse_xhttp.a" "$output"
    exit 0
fi
RUSTFLAGS="-Cprofile-use=$work/merged.profdata" cargo build --release --locked --offline --features profile-run
cp -- "$CARGO_TARGET_DIR/release/caddy-se-h2c-stream-router" "$output"
