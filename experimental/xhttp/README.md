# Caddy SE XHTTP · ead1040b

[Experimental single-process Caddy with TLS and L4](UNIFIED.md)

The standalone Linux component serves loopback h2c behind a trusted TLS endpoint. Keep a separate Caddy or equivalent for certificates, L4 and static files. It does not read a Caddyfile. Do not bind it to a public interface. Use separate ports for the fallback and listener to avoid a loop.

[Release](https://github.com/Equinox-e/Caddy-SE/releases/tag/xhttp-ead1040b) · [Paired results](../../docs/XHTTP.md)

## Build and smoke test

Use Linux amd64, Rust 1.85.1, Cargo, Python 3, patch, a C toolchain and Go 1.27.2 for the included synthetic fixture. Run in a clean, disposable build directory. The wrapper patches private copies of h2 and Tokio, runs tests and builds the router. For profile training, install llvm-tools-preview with rustup and use `sh build.sh --pgo` instead. Leave ports 7662 and 7664 free during training. Profile data depends on timing. A rebuild may have a different hash.

```sh
sh build.sh
(cd fixture && go build -trimpath -o ../fixture-probe ./probe)
./fixture-probe -fixture 127.0.0.1:7664 &
origin=$!
sh run.sh &
proxy=$!
trap 'kill "$proxy" "$origin" 2>/dev/null || true' EXIT
sleep 1
./fixture-probe -proxy 127.0.0.1:7662 -stream-one -mixed-packets -rate 24 -seconds 16
```

The example checks synthetic streaming and packet traffic. It does not run an Xray server. For the release archive, verify SHA256SUMS before extracting and run `sh run.sh`. Adjust LISTEN, GRPC, XHTTP, FALLBACK, GRPC_PREFIX and XHTTP_PATH in the environment. The default fallback expects an independent HTTP server on 127.0.0.1:7661. The release executable SHA-256 is `ead1040b5901a74c74bbb5b5d47914abce0e506a07ac7e5d04e06fd4de6ac9f3`.

## Implementation notes

The experimental router runs on one Tokio executor thread and forwards
Hyper body frames between loopback connections without a proxy copy buffer.
It accepts HTTP/1.1 and h2c. The gRPC and XHTTP paths use h2c upstream.
The fallback uses the incoming HTTP version.

For the unpatched baseline build with Rust 1.85.1 or later using `cargo build --release --locked`.
Run `cargo test --locked` to check path normalization, loopback binding,
HTTP/2 authority, preface replay and streaming in both directions.

```sh
./target/release/caddy-se-h2c-stream-router \
  -listen 127.0.0.1:7662 -grpc 127.0.0.1:7664 -xhttp 127.0.0.1:7664 \
  -fallback 127.0.0.1:7661 -grpc-prefix /grpc/ -xhttp-path /transport.js
```

Pass `-direct-h2 on` to use the direct h2c upstream connection, or
`-direct-front on` to accept the HTTP/2 preface through the direct frontend.
The same listener can forward HTTP/1.1 through Hyper. With both options
enabled, `-inline-streams on` polls the first active stream in the connection
task and schedules other concurrent streams separately.
Use `-inline-streams packet-up` to inline only canonical XHTTP packet uploads
that meet the small-body criteria below.
Use `-inline-streams xhttp-packets` to also inline the first eligible
bodyless XHTTP GET. Long XHTTP POSTs, gRPC and fallback routes still run as
separate stream tasks with this setting.
Use `-inline-streams xhttp-duplex` to also inline the first active XHTTP POST
with a streaming body. The connection is polled before that POST to make newly
received DATA available to its upload during the same task poll. Short packet
uploads and eligible GETs keep the stream-first order.
Use `-inline-streams xhttp-duplex-flush` to also poll the downstream connection
after a queued streaming response DATA block of at most 16 KiB. The extra
poll runs only when the first connection poll left no incoming request ready.
Use `-inline-streams xhttp-duplex-packet` to also poll one bounded packet-up
POST in the connection task while the duplex stream is active. Additional
requests keep their own tasks.

With both direct modes enabled, `-join-xhttp-streams on` drives the two
directions of a streaming XHTTP POST in the same task after the upstream
response starts. A successful response close still lets the upload complete.
With `-join-xhttp-streams on`, `-eager-xhttp-upload on` also attempts one
nonblocking poll of the shared upstream connection after queuing a streaming
upload DATA block of at most 16 KiB. The upstream task retains its I/O waker
and continues sending when the socket becomes writable.

With both direct modes enabled, `-coalesce-packets on` lets the router queue
the first DATA frame with the upstream HEADERS for a small XHTTP packet-up
request. The option applies to `POST <xhttp-path>/<session>/<numeric-seq>`
with a nonempty declared body of at most 16 KiB and no `Expect` header. The router
waits for the first frame with a 1 ms timeout, then streams any remaining
frames. The option defaults to off.

Use `sh build-read-buffer.sh ./caddy-se-read-buffer` to build and test the
experimental 32 KiB HTTP/2 read buffer. It prepares a temporary copy of the
locked h2 dependency.

Set `CADDY_SE_READ_RECLAIM=on` to reclaim empty receive-buffer storage before
reading a default-size HTTP/2 DATA frame. This attempt makes no allocation
and preserves any outstanding payload slices.

Set `CADDY_SE_STREAM_WINDOW_128K=on` to test a 128 KiB receive window for
each direct HTTP/2 stream. The connection receive window remains 512 KiB.

Set `CADDY_SE_RECEIVE_CREDIT=on` when running that script to test combined
DATA receipt, flow-control credit release and end-of-stream detection.
This mode uses `patch` to update the temporary h2 0.4.21 source and the
router. The ordinary Cargo build uses the registry version of h2.

Set `CADDY_SE_BODYLESS_HEADERS=on` to test sending final HEADERS without
allocating a separate stream handle for a body. The same patch skips
reclaiming written DATA when the codec has no completed DATA frame.

Set `CADDY_SE_SOCKET_WRITE=on` to test scalar writes for contiguous frames
and a two-slice vectored write for contiguous DATA and its headers.
Fragmented buffers retain the generic write path.

Set `CADDY_SE_STREAM_SEND=on` to reserve flow-control credit and queue a
complete streaming DATA block under the same lock when the credit is
available. The normal partial-frame path uses the reservation if the
complete block does not fit.

Set `CADDY_SE_RESPONSE_BATCH=on` to enqueue final HEADERS and already
available final DATA of at most 16 KiB in one operation. If the
first body frame is pending, the router sends HEADERS immediately and
streams the remainder. An empty final DATA frame ends the receive stream
without adding an empty body frame to its queue. Choose either this
response writer or `CADDY_SE_BODYLESS_HEADERS`.

For a build with profile-guided optimization, install the Rust
`llvm-tools-preview` component and use
`sh build-profiled.sh /path/to/synthetic-probe ./caddy-se-profiled`.
Use the probe in `cmd/caddy-se-h2c/probe` and run the build in a private
network namespace or container. Training uses synthetic XHTTP and gRPC
traffic on loopback ports 7662 and 7664. [Rust PGO documentation](https://doc.rust-lang.org/rustc/profile-guided-optimization.html)

Use `sh build-read-buffer.sh --profile /path/to/synthetic-probe OUTPUT`
to combine the read-buffer experiment with the same profile-guided build.
Set `CADDY_SE_PROFILE_INLINE_STREAMS=off` and
`CADDY_SE_PROFILE_COALESCE_PACKETS=on` to train the packet-up configuration.
Set `CADDY_SE_PROFILE_STREAM_ONE=on` to include a verified, long-lived
duplex XHTTP stream in the training profile. Use a probe that supports
the `-stream-one` flag.
Set `CADDY_SE_PROFILE_JOIN_XHTTP_STREAMS=on` to train with joined duplex tasks.
Set `CADDY_SE_PROFILE_EAGER_XHTTP_UPLOAD=on` to train with eager upload polling.
Set `CADDY_SE_PROFILE_MIXED_XHTTP=on` to add simultaneous stream-one and
packet-up traffic on one HTTP/2 connection. This requires a probe with
`-mixed-packets`.
