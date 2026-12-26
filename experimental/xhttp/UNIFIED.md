# Experimental single-process build

The unified Linux amd64 executable links the ead1040b-derived router into Caddy with cgo. It contains Caddy HTTP, TLS and Layer 4 modules. Xray runs separately. The standalone release keeps its own build and configuration.

## Build

Use the [standalone prerequisites](README.md#build-and-smoke-test) plus the Go toolchain and a working C linker. In a clean checkout run

```sh
cd experimental/xhttp
sh build-unified.sh --pgo
cd ../..
./caddy-se-unified list-modules
```

Omit --pgo for a development build. The build script runs the Go integration tests with the embedded library. Use a fresh build directory to avoid mixing static archives. Build hashes can differ after profile training.

## Dedicated HTTP/2 socket

The following local fixture demonstrates the direct TLS route and an independent website in the same process. Supply a localhost certificate and its private key at the paths below. The upstream ports must serve h2c and the paths must match your backend configuration. The demo assumes separate isolated test services. Keep the listener on loopback during testing.

```caddyfile
{
    admin off
    http_port 7679
    layer4 {
        127.0.0.1:7673 {
            route {
                se_tls {
                    certificate /etc/caddy/fixture/cert.pem
                    key /etc/caddy/fixture/key.pem
                    grpc 127.0.0.1:7676
                    xhttp 127.0.0.1:7676
                    fallback 127.0.0.1:7677
                    grpc_prefix /grpc/
                    xhttp_path /transport.js
                }
            }
        }
    }
}
https://localhost:7678 {
    bind 127.0.0.1
    tls /etc/caddy/fixture/cert.pem /etc/caddy/fixture/key.pem
    respond "unified" 200
}

```

Validate with `./caddy-se-unified adapt --adapter caddyfile --config ./Caddyfile --validate`. The example disables the admin endpoint. To test live reloads use a protected local admin endpoint instead.

On x86-64 machines missing AES or PCLMULQDQ, the direct handler prefers ChaCha20-Poly1305 when offered. It keeps all ring default suites, including AES-GCM for clients without ChaCha20. Other CPUs keep the default ordering. This applies only to the dedicated rustls handler. The selected ring provider does not implement post-quantum key exchange. Check negotiated suites and compare against a control using the same TLS settings before attributing changes to HTTP/2 processing.

The terminal se_tls handler requires a raw TCP connection. It forwards any bytes prefetched by L4 matching exactly once. It uses rustls, explicit PEM files loaded at provisioning and ALPN h2. Reload the configuration after replacing the certificate. It does not apply Caddy-managed TLS policies, client authentication, HTTP middleware or automatic certificate renewal on that route. It consumes the entire matched connection. Keep other protocols on their own L4 routes. A separate Caddy website can still use the standard TLS stack.

## Client address handling

The embedded router derives X-Forwarded-For from the connected TCP peer once per connection, overwrites X-Forwarded-Proto with https for se_tls (http for plaintext), and derives X-Forwarded-Host from the request authority. It strips incoming Forwarded and X-Real-IP. The client cannot supply an earlier hop through these headers. If another proxy terminates TLS before the internal h2c listener, the socket peer will be that proxy. No trusted external proxy chain is configured here.

In the isolated stock Xray 26.7.28 fixture, the XHTTP and gRPC server inbounds use the following streamSettings fragment to consume the forwarded IP.

```json
{"sockopt":{"trustedXForwardedFor":["X-Forwarded-For"]}}
```

Only enable header trust on an isolated backend reachable exclusively through a proxy that replaces those headers. Every process that can reach that listener could otherwise assert a different address. The forwarded IP carries no client port. For raw TCP routes in the fixture, the L4 proxy sends PROXY v2 and the receiving Xray inbound has acceptProxyProtocol enabled in sockopt. Both ends must agree. Restrict access to those inbounds to the proxy as well.

## Caddy-managed TLS

For deployments that require Caddy TLS policy, terminate TLS in Caddy and route trusted plaintext HTTP/2 to this global application in the same process.

```caddyfile
{
    admin off
    se_xhttp 127.0.0.1:7671 {
        grpc 127.0.0.1:7676
        xhttp 127.0.0.1:7676
        fallback 127.0.0.1:7677
        grpc_prefix /grpc/
        xhttp_path /transport.js
    }
}
```

This snippet only creates the internal listener. Configure a separate L4 route for TLS termination and proxy it to 127.0.0.1:7671. Keep the fallback port distinct. Both modes admit sockets through a bounded queue. During a configuration reload existing connections can keep the previous runtime alive until they close. Stopping the process itself terminates those connections. Include overlapping configurations in capacity tests.

## Optional deferred Markdown initialization

Run `SE_DEFER_MARKDOWN=1 sh build-unified.sh --pgo` from this directory on Linux with Python 3 available. This opt-in build keeps the Markdown template function and syntax highlighting. The first call loads the Chroma lexers and styles through Go's sync.OnceFunc. Concurrent first calls wait for initialization. Include that cold request in tests for sites using Markdown. Once loaded, the registries stay resident.

The build uses a temporary copy of Chroma v2.24.1, a separate Go module file and an overlay for the Caddy template helper. It checks the dependency graph before patching. Review the initialization order and all registry consumers when upgrading dependencies. The regular build is unchanged. The SE process can separately be run with `GOGC=25` to test the tradeoff between collection work and peak heap usage. This setting is independent of the build flag.

## Optional deferred text tables

Run `SE_DEFER_TEXT=1 SE_NONBLOCKING=1 sh build-unified.sh` on Linux amd64 to combine the nonblocking relay with deferred text processing. This option includes `SE_DEFER_MARKDOWN=1`. The build creates private copies of the pinned Goldmark, Blackfriday, Smallstep CLI utilities and Semver modules. It defers 39 regular expressions, a Unicode folding table and HTML entity lookups until first use. Certificate handling and the available Caddy modules stay the same.

This trades startup allocations for work on the first relevant call. Measure cold requests separately on template-heavy sites. Go's `sync.OnceValue` shares each initialized object across concurrent requests. The build tests concurrent first use in a fresh process. For dependency upgrades, review the private identifiers, compiler calls and all uses before updating the version and read-count checks in `defer-text.py`. Run the upstream tests with the generated module file. Unset `SE_DEFER_TEXT` to build without this option.

## Optional stream relay on Linux

With `SE_READY_RELAY=1 sh build-unified.sh --pgo`, a single downstream TCP socket and a single TCP or Unix stream upstream use the Go network poller with a buffer borrowed for each read. On EAGAIN the buffer is returned before the goroutine waits. While a write is blocked the relay holds its chunk until that write completes. The cache keeps at most four idle 32 KiB buffers across listeners. This is a cache limit only. Size memory for simultaneous writes under backpressure.

The path replays any bytes consumed during matching once, then forwards the stream in both directions. Each read direction propagates EOF with a half-close. No additional pipe descriptors are required. Wrapped sockets, UDP, Unix datagrams, Unix sequenced packets, multiple upstreams and kernel relay paths retain their existing handling. Traffic terminated by se_tls uses the embedded router separately.

A local stream target may use a Caddy network address such as `unix//run/backend/stream.sock`. Restrict access to the socket directory to the two services. When using PROXY v2, enable it at both ends and verify the source address in the receiving service. The listener must accept the header only from a trusted proxy. Do not rely on filesystem permissions for Linux abstract sockets.

This experiment targets long-lived, intermittently active connections. Test both low and high concurrency and report the full server memory peak alongside the proxy figure. Rebuild without the flag to disable this path. It can be combined with `SE_DEFER_MARKDOWN=1`.

### Nonblocking stream calls on Linux amd64

Run `SE_NONBLOCKING=1 SE_DEFER_MARKDOWN=1 sh build-unified.sh --pgo` to build the experimental stream path. `SE_NONBLOCKING=1` enables the readiness relay and adds the `se_nonblocking` tag. The flag is a build option. To keep the readiness relay with its original I/O, build with only `SE_READY_RELAY=1` and the same Markdown setting. The default build remains unchanged.

For eligible TCP and Unix stream pairs, each transfer uses a bounded nonblocking receive or send inside a Go RawConn poll callback. The syscall runs without handing the Go execution context to another thread. MSG_DONTWAIT is required on every call. An empty socket still parks in Go's network poller. The writer accounts for partial sends, honors deadlines and uses MSG_NOSIGNAL. A short read can be followed by more immediately available bytes. The relay continues reading until the socket reports EAGAIN or the stream ends. Go still owns both descriptors. The TLS matcher, PROXY header, prefix replay, half-closes and two-direction flow control are unchanged. The embedded HTTP/2 handler has its own I/O path.

The original relay is used on other architectures and with Go race or sanitizer instrumentation. The test suite creates local Unix sockets with a deliberately small send buffer, forces a partial write and a timeout, resumes from the returned count and checks the exact received stream. It also checks closed connections and simultaneous uploads and downloads. Test backpressure and tail latency under the actual deployment workload before enabling the option. On Linux, switching from read/write to recvfrom/sendto changes the meaning of the syscr/syscw counters in /proc/PID/io. Compare delivered bytes, CPU, scheduler statistics and latency across these implementations.

## Routing a buffered ClientHello

When a complete ClientHello is the only handshake in the first TLS record, the built-in SNI-only matcher can parse it directly from the frozen TCP buffer. The bytes remain available to the next route and the eventual handler. The ordinary reader still handles fragmented records, wrapped connections and custom matchers. A pattern with placeholders is expanded on each match. Literal patterns skip creation of the placeholder resolver.

From `cmd/bedolaga-caddy` run the regression tests and the three-rule microbenchmark with the same Go toolchain on each build.

```sh
go test -count=1 -run '^TestSE' -bench '^BenchmarkSEMatchSNI$' -benchmem -benchtime=30000x github.com/mholt/caddy-l4/modules/l4tls
```

The benchmark reuses the buffered synthetic hello to measure rule evaluation. For a service-level comparison, measure both fresh tunnels and multiple exchanges over an established tunnel. Include the CPU time of the local TLS website used by Reality in the server group. Verify cipher preferences on that site as well as on the public-facing HTTP/2 listener. A client offering AES first and another offering ChaCha20 first can expose a policy difference hidden by a default handshake. Also check an AES-only client. Use identical server Xray settings when measuring the effect of replacing the proxy.

## Measurement

Measure the entire server cgroup containing the proxy and stock Xray. Compare matching payloads with clients and origins outside the server cgroup. Report both a control with a separate L4 hop and a direct TLS control. Record direction-specific p99, CPU time, peak memory, throughput, socket counts, file descriptors, errors and throttling in both CPU assignments. A warm cgroup can omit file pages charged to another cgroup, so also check process memory mappings. A successful TLS smoke test alone does not establish production parity.

See the [gRPC results and offline scorer](GRPC-MEASUREMENTS.md) for paired measurements with matched and independently tuned Xray settings.
