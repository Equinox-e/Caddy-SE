# Experimental native HTTP engine

## Experimental TLS worker

On Linux, `python3 build.py --tls` builds `native-http-tls-release`.
It uses the OpenSSL development headers and shared libraries. The worker
accepts an inherited TCP listener with
`--tls-fd FD UPSTREAM_IP UPSTREAM_PORT CERT_PEM KEY_PEM`. The current test
profile uses HTTP/1.1, TLS 1.3 and ChaCha20-Poly1305.

For controlled TLS I/O experiments, add `--tls-buffer-size 16384` or
`--tls-buffer-size 32768`. The default remains4096 bytes. The option requires
`--tls` and produces a separately named binary and build directory. All sizes
keep the same65536-byte read budget per event; larger blocks can reduce calls
for large responses but increase memory held by blocked connections and the
bounded free-block cache. Compare CPU, complete process memory and scheduled
latency at the same connection count and network MTU before selecting a size.
This build option does not change Caddy's default worker selection or image.

The experimental `--tls-buffer-size 65536` profile transfers complete
parsed response blocks into an empty TLS output queue. Parsed partial data is forwarded at the end of a read event, including
when a fixed-length origin pauses after its headers or a small prefix.
This applies to small and large fixed-length replies. Opportunistic
gathering uses only nonblocking reads within the existing budget; it never
waits for the origin to fill a minimum block. A pending TLS retry keeps its
original data and length.
The total read budget remains 64 KiB per event. The worker retains at
most 16 unused large blocks, or 1 MiB of buffer payload, across the managed
listener group. A two-worker group gives each worker eight unused blocks;
a one-worker group retains sixteen. The controller supplies this count to
each child, including replacement workers, overriding inherited metadata.
Standalone workers use the one-worker budget unless the internal
`BEDOLAGA_HTTP_WORKER_COUNT` is set to `1` or `2`; other values are rejected.

The controller also assigns each TLS worker an internal
`BEDOLAGA_HTTP_WORKER_INDEX`, overriding inherited group metadata on startup
and replacement. When a two-worker group is allowed exactly two CPUs, each
worker stays on a different allowed CPU. Single-worker groups and broader CPU
sets keep their scheduler policy. Standalone workers without an assigned
index keep their affinity. This policy also applies to the smaller TLS buffer
profiles; it does not change CPU quotas, listener sharing or buffer sizes.

This profile sets `TCP_NOTSENT_LOWAT` to 64 KiB for accepted TLS sockets.
It leaves the TCP send buffer autotuner enabled so the send window can grow
for remote clients. Live connection buffers and pending TLS retries remain
owned until consumed. This option does not cap the loopback origin receive
buffer. Use the same TLS library,
cipher, network MTU, rates and whole-process memory accounting when
comparing this profile with another build.

An optional [AWS-LC TLS write-batch patch](../native-http2/aws-lc-tls13-write-batch.patch)
groups standard records in one socket write. Its [build and retry tests](../native-http2/README.md#optional-tls-13-application-write-batching)
are separate from this buffer-size option.

The worker reads the source address from the accepted TCP connection and
uses `https` in the forwarded scheme. Send `SIGHUP` after replacing the
certificate and key to load the new pair. Existing connections keep their
TLS context. An invalid pair leaves the previous context active.

This worker is available for standalone experiments. Caddy's certificate
manager and configuration reload still need integration with this mode.

The inherited-listener modes accept an internal `--control-fd FD` argument.
The controller supplies a connected Unix `SOCK_SEQPACKET` socket. The worker
reports `R` after initialization with accepts paused. It acknowledges `A` after
enabling accepts and `P` after pausing them. Paused workers continue to serve
accepted connections. `D` releases the worker's listener copy, replies with
`D`, and drains its accepted connections for up to 30 seconds. The controller's
listener and its pending connections survive these commands. Run
`worker-handoff.py --native ./native-http-release` to test a replacement,
rollback and an in-flight request. The research Go controller uses the protocol
for startup and for supported handler changes on existing listeners.

R84 adds an internal `--static-fd LISTENER_FD BODY_PROFILE_FD` contract for
bounded literal static responses. The research Go planner prepares the private
body profile and selects this path automatically; default startup is unchanged.
For ordinary persistent HTTP/1.1 requests, a worker reuses the formatted static
header and body until the `Date` second changes. `HEAD`, `CONNECT`, HTTP/1.0 and
connection-close replies still use per-request framing. The differential test
checks the wire responses and verifies a `Date` refresh on a persistent socket.
The worker parses complete headers from the receive block and copies only
headers that span several reads into an accumulation buffer. It finds the first
CRLFCRLF across receive boundaries and leaves following body or pipelined bytes
buffered for their own framing. The existing size limit applies to the
accumulated header.
The local response path performs the same request and framing validation, then
skips generating upstream request bytes. Proxy requests keep the header rewrite.

The proxy serializes each header field with a single capacity check. The common
HTTP/1.0 and HTTP/1.1 Via values use fixed formatting. The first four Connection
fields are indexed during validation so hop-header checks can reuse their values
even when unrelated fields appear between them. Larger groups use the existing
bounded header span. The header benchmark verifies byte-for-byte equivalence of
the serialized fields while measuring the header preparation cost.

Release and sanitizer comparisons matched full Caddy for 70 static cases,
including HEAD/empty body, HTTP/1.0, CONNECT, Expect and pipelining. Proxy
regressions and a two-worker joint stock-VLESS fixture passed. Resource savings
and whole-product superiority remain unmeasured.

The R83 joint-startup prototype is documented in
[Native HTTP runtime research](../../docs/NATIVE_HTTP_RUNTIME_RESEARCH.md).
It automatically plans a bounded HTTP class only in a research build; default
startup and the Dockerfile continue to use the complete Go implementation.

This independent research engine parses HTTP/1 messages, preserves escaped
origin-form paths, translates absolute-form targets, sanitizes forwarding and
hop headers, validates body framing and streams fixed/chunked messages. It
supports a bounded request-method queue for HEAD and pipelining and a raw tunnel
after a valid Upgrade response. It is not enabled by `caddy run` or the Dockerfile.

Build on Linux with a C compiler, Python3 and zlib development/static libraries
(`zlib1g-dev` on Debian/Ubuntu), using `python3 build.py` or `python3 build.py --asan`.
Run core sanitizer assertions with `python3 build.py --test`; run network checks
with `python3 differential.py --control /absolute/path/to/caddy --output /absolute/new/results`. The executable
accepts `LISTEN_PORT UPSTREAM_IPV4 UPSTREAM_PORT`. This explicit research command
is not the intended final user flow. Default startup/config integration remain
unfinished.

The research transport now limits pending upstream TCP dials to three seconds,
matching Caddy's default HTTP transport. Its event loop handles this deadline
without a timer thread or a user setting. `100 Continue` waiting starts after
the upstream connection completes; a failed dial returns `502` without a
premature interim response. A blocked interim response cannot cancel the dial
deadline. Idle connections do not acquire a dial timer.

The qualified R81 change passed six deterministic event-loop cases under
AddressSanitizer/UndefinedBehaviorSanitizer, a negative test with expiry handling
disabled, and real dropped-SYN tests against full Caddy in an isolated network
namespace. GET and `Expect: 100-continue` both returned only `502` after about
three seconds in both implementations. The 17 default HTTP cases, 50 policy
cases, eight response-buffering cases per implementation and concurrent slow
upload/download tests also passed. Private evidence SHA-256:
`a9dac6b84d125922051747a07b44c8a85bf5b083910af5f6a316d4807724260c`.
These are correctness checks, not throughput or latency superiority evidence.
Automatic integration, configurable transport deadlines, complete timeout
semantics and whole-product comparisons remain unfinished.

The engine also accepts a launcher-owned listener with
`--listen-fd FD UPSTREAM_IPV4 UPSTREAM_PORT`. This is an internal integration
contract for a socket already bound/listening by the launcher. It validates
that the descriptor is a listening IPv4/IPv6 TCP socket, preserves its binding,
and sets nonblocking/CLOEXEC flags. It does not rebind the address. The legacy
research port command remains available. Ordinary Caddy startup and the default
image do not yet select this engine.

R82 qualified IPv4, IPv6-only and dual-stack inherited listeners, two keep-alive
requests per client, canonical IPv4-mapped peer addresses and rejected
descriptors. Scoped IPv6 addresses omit their zone in `X-Forwarded-For`, as Caddy
does. This was checked against full Caddy using real link-local TCP traffic in
an isolated network namespace; the zone-preserving negative variant fails that
comparison. Unit/address assertions, the deadline assertions, release/ASAN
handoff checks, 17 default/50 policy HTTP cases and concurrent backpressure
checks passed. The corrected release also passed handoff tests on the dedicated
test host. These verify ownership and behavior, not CPU/RAM or nginx superiority.

Reproduce the handoff network checks on Linux with
`python3 listener-handoff.py --native /absolute/path/to/native-http-asan --output /absolute/new/results`.
Qualified private evidence SHA-256:
`cc6bd5c378406e8f53d0eb1b43363c2a9d22cdfff4555d86770914985996901a`
and dedicated-host checks
`5ae9f9e2016473de85c4d3ed795d0d134e674e570d338ee6a934c1dc926f8828`.

The build fetches the generated C release of [llhttp9.4.3](https://github.com/nodejs/llhttp/tree/release/v9.4.3),
verifies its archive and license hashes and retains its MIT license. Our native
sources use Apache2.0. Generated parser code alone suppresses unused-parameter
warnings; our code compiles with `-Wall -Wextra -Werror`.
The gzip decoder links zlib under its [retained license](ZLIB_LICENSE).
Build manifests record the zlib header version and static-library checksum.

The experimental transport automatically requests gzip when Accept-Encoding and
Range are empty and the method is not HEAD. Only automatically negotiated gzip
is decoded; explicit client encodings pass through. Decoding uses fixed4KiB
compressed/output blocks plus zlib state, follows downstream backpressure,
validates CRC/truncation, and supports concatenated members. HTTP/1.1 decoded
responses use chunked framing; HTTP/1.0 uses connection close. Small-response
buffering, arbitrary/invalid trailer fields and complete status-specific compatibility are not
qualified. This does not enable the engine in normal Caddy startup.

Run real compressed-body checks with:

```sh
python3 gzip-stream.py --native /absolute/path/native-http-asan --control /absolute/path/caddy --output /absolute/new/gzip-results
```

The probe checks payload hashes, upstream encoding values, explicit encodings,
Range/HEAD, malformed streams, slow readers and response pipelining. It is a
correctness probe and supplies no throughput, CPU or latency qualification.

Current validation covers17 differential scenarios against the complete Caddy
pipeline: escaped URI and forged-forwarding/hop/underscore headers,absolute URI,
fixed/chunked bodies and trailers,HEAD,duplicate/missing Host,conflicting/equal
Content-Length,invalid header name,extension method,128KiB responses,chunked
response,201-request pipeline,keepalive,Upgrade echo and SSE header-before-body delivery. An additional48-client
streaming check transferred6MiB with no sanitizer finding or descriptor growth.
Status/payload/pipeline equivalence is narrower than full protocol compatibility;
error bodies,all response headers and all trailer semantics are not exhaustively
compared. TLS,HTTP/2/3,timeouts/full logging,lifecycle,retries,upstream pooling,
EOF-framed reuse and configuration integration are still unqualified.

A dedicated-server research pilot completed9 interleaved windows with150k
requests/window and200 workers,zero errors. Proxy usedCPU1,origin/generatorCPU0,
local veth,1KiB responses,HTTP/1.1 keepalive withoutTLS,UID10001,no capabilities,
512MiB cap and no CPU quota. Research median14513.66RPS/5.224CPU seconds/5.005MB
RSS/p9925.233ms; full Caddy11531.00/13.049/69.181/30.665;
nginx16626.36/5.438/12.624/22.246. This is an incomplete engine result,not a
Caddy product win. The co-located fixture does not measure maximum capacity.

Measured R1 binary SHA256:
`d9a3715d60044b9774400cc9c6558f49b4c4ac98927567685e94d013cfbdd4c3`.
Pilot raw SHA256:
`aeb8f0d0f968dfbc930b8909ea8fd1b6238beebba19bc5c748574208ce205fa9`.
No production use,publication or deployment.


R2 combines headers and body bytes already available in one ready-event batch;
header-only streaming flushes without waiting for a subsequent packet.
`benchmark.py` preserves explicit `--nginx-forwarding default|matched` cohorts
and records per-core,origin and generator CPU to identify fixture saturation.


### 2026-10-09 — native HTTP R2: batched writes and measured fixture limit
Local R1 checkpoint is commit74cea24. Research R2 coalesces headers and already-available body data in one send; it flushes each ready-event batch, including header-only SSE before future body data. No automatic Caddy activation. Core ASan/UBSan assertions and17 differential scenarios against full Caddy passed, including streaming headers before body,201-request HEAD pipeline,Upgrade,framing/header cases and48 concurrent128KiB streams. No sanitizer report or FD growth. Scope remains selected statuses/payloads/pipeline,not exhaustive HTTP compatibility.

Two dedicated185 cohorts each completed9 interleaved windows,150k requests/window,200 workers,three repeats,zero errors. HTTP1 keepalive,1KiB,noTLS; proxyCPU1 and origin+generatorCPU0 on local veth; UID10001,capabilities0,512MiB,noCPUquota. Default nginx cohort medians: current Caddy11436.91RPS/13.211CPU-s/69.534MB sampledRSS/p9931.015ms; research15294.27/4.795/5.005/23.884; nginx15988.46/5.561/13.443/22.855. R2 is33.73% faster than Caddy in this fixture,but4.34% behind nginx and has worse nginx-relative p99. RawSHA26bd7634e7f9c475d8af6c012e1001cdbbbdde2b6255928e035d3efe68b16a63.

Separate matched-forwarding nginx cohort adds explicit Host,X-Forwarded-For/Proto/Host andVia to nginx. Medians: Caddy11553.03RPS/13.066993CPU-s/69.623808MB RSS/p9931.356136ms; research15205.78/4.823058/5.005312/23.605977; nginx15937.32/5.508530/13.398016/22.494637. RawSHAcd470e8a3a1b7f364628db7086ad9d259f273c8c577637fed3b7290aadb41871. The default nginx cohort is preserved independently.

New per-core/process observations establish a fixture bottleneck: research CPU0 busy99.80%,proxyCPU1 busy49.27%; nginx99.79%/60.82%; Caddy87.61%/99.24%. Research origin4.22CPU-s and generator5.747CPU-s over10.007s observed; nginx3.88/5.653 over9.557s. Co-located origin+generator are saturated. These RPS are bounded fixture results,not maximum proxy capacity; CPU headroom does not prove an unmeasured capacity gain. Next capacity comparison must separate generator/origin and calibrate network/load ceilings.

R2 releaseSHA1570faaec991a5bdd8eaad23164746163f43ca577840545a450da7263bb3bac7; compiler/pinned parser/source manifest retained. TLS,H2/H3,timeouts,full logging,config/reload lifecycle,retries/pooling and compatibility qualification remain incomplete. All local cohorts terminal and benchmark containers removed. No production change,push,publication,repository recreation or deployment. Goal ACTIVE.


R3 returns drained I/O blocks to a bounded shared cache instead of retaining16KiB per idle connection. Run `python3 backpressure.py --native ./native-http-asan --output /absolute/new/stress-results` after the sanitizer build for the160MiB ownership/streaming stress. The benchmark accepts `--baseline-kind native` for engine A/B controls.


### 2026-10-09 — native HTTP R3: release per-connection I/O buffers
Previous local external-calibration checkpoint is30e8f93. Replaced four permanently embedded4KiB I/O buffers per connection with event-loop-owned blocks allocated only while bytes are buffered. Fully consumed input and fully sent output return to a bounded64-block shared cache; blocked endpoints retain their own blocks. Connections retain parser/header state and the bounded request queue. No new user setting or automatic frontend activation. Product CLI/Dockerfile remain unchanged; this is still an independent HTTP1 research engine.

Core sanitizer assertions and17 differential scenarios passed again. New ASan/UBSan backpressure stress ran two rounds of8 concurrent8MiB downloads (read pause then throttled reads) plus8 concurrent2MiB uploads to a throttled origin:167772160 bytes verified,FD5->5,exit0,no sanitizer output. This tests buffered ownership/reuse and byte integrity,not full production semantics. ReleaseSHAce950c682d7cf2ff53d8587929c67c3e9de06bafff67dca8e457cab1a15e66bc; ASANSHA364a827b36e19ccf10306b7eb8feca8b296c4448101d05d87fadd7f9d64967ee; source/compiler manifest retained.

External memory qualification:2000 workers,100krequests/window,three interleaved repeats of R2/R3/nginx,32 sequential warmups,about34ms RTT. Median sampled RSS R2=42.246144MB,R3=9.547776MB,nginx=23.728128MB. R3 reduces RSS77.40% versus R2 and59.76% versus nginx for this fixture. Median proxy CPU-s R2=3.167484,R3=3.209298,nginx=3.663215; median RPS18311.37/18451.61/18143.03; median p99ms280.077/371.037/343.898. RPS ranges overlap and client steal varies. R3 is NOT a demonstrated latency/throughput win; external p99 is worse and remains unresolved. Both research versions have zero errors across their windows; nginx has2 fetch errors in one window. Do not promote the error-containing,load-limited series as final nginx superiority. One observer's SSH stdout was lost after case6; unusable client+host pairing excluded,origin restarted and remaining4 windows resumed. Failed observation retained separately; no timed window spans the restart.

Separate local A/B control:9 windows,150krequests each,200workers,three repeats,matched nginx forwarding,proxyCPU1/client+originCPU0,local veth,zero errors. This removes external client steal but retains the known origin/generator bottleneck.

| Variant | Median RPS | Proxy CPU-s | Sampled RSS MB | p99 ms |
|---|---:|---:|---:|---:|
|R2|15472.28|4.739697|5.005312|23.585883|
|R3|15105.40|4.728579|1.748992|23.750800|
|nginx|15615.81|5.586700|13.414400|24.254051|

Local R3 versus R2: RPS-2.37%,CPU-0.23%,p99+0.70%. These bounded,load-limited values do not establish maximum capacity or universal latency improvement. Raw localSHAe836360e2d0b299b6372e3c720e77f358cefa2bc69bc23b04c345bf9d05af892; externalSHA2b2196d2496aebe67bb551b88f3ed84f5171b56e7f89f50d0f9eb7a7e9998828.

Evidence correction: the file originally named20261009-native-http-research-r2-manifest.json was downloaded from a stale legacy root manifest and actually described R1. Preserved it as20261009-native-http-r2-mislabelled-r1-manifest.json. Rebuilt R2 from local commitd748009 and pinned parser/compiler,exactly reproduced measured binarySHA1570faaec991a5bdd8eaad23164746163f43ca577840545a450da7263bb3bac7,and replaced the R2 manifest with that verified reproduction manifest. Git-normalized LF source hash differs from the original CRLF upload; compiled binary is identical. R3 uses the actual .build/release/manifest.json. No binary result is reassigned to a different engine.

Benchmark harness supports explicit native baseline for A/B comparisons and rejects unsupported Go pprof collection for the C engine. All cohorts terminal; containers/origin removed,ports closed. TLS,H2/H3,timeouts,logging,routing/config/reload integration,full compatibility and VPN lifecycle remain open. No production changes,push,publication,repository recreation or deployment. Goal ACTIVE; memory improvement is a research result,not completion.


### 2026-10-09 — R9 bounded ordinary-response buffering
Research HTTP engine only; normal Go Caddy/root image, native VPN routing and unchanged official Xray are unaffected. Added an explicit sendable prefix to each existing 4KiB output block. Ordinary fixed-length responses may retain a partial block until completion/full block; completed replies remain sendable ahead of the next buffered reply. Requests, local/interim replies, SSE, unknown-length streams and Upgrade remain immediate. EPOLLOUT follows sendable bytes rather than all queued bytes, preventing a writable-socket spin while waiting for origin data. No extra output block or tuning switch introduced.

New reproducible `experimental/native-http/buffering.py` compares delayed origin fragments with the complete Go1.25.1 Caddy control (SHAa17d2e8abb931f44c1658f132b370a2f141cd7dd23d515c1b296cc311fc112e3), not the historical literal production binary or the new Go1.27.2 root image. Eight cases per variant cover first fragments of1/1024/2048/4096/8192bytes, SSE, chunked streaming and an already-complete pipeline prefix. Frozen R8 fails four selected timing checks; R9 and Go pass all eight. All bodies intact; held proxy CPU<=0.01s over each150ms observation, no detected writable spin. Full wire equivalence is not claimed: response headers differ and the large-response tail flush policy is not identical to Go's two-level buffering.

Independent strace runs (excluded from timed performance results) directly show a two-byte fixed response arriving as header+X then Y uses two downstream sendto calls in R8 and one in R9. This proves the selected syscall reduction, not a universal packet-count or throughput improvement. Traces and exact early wire bytes retained.

Core ASan/UBSan assertions pass; default differential17 pass, expanded38/41 pass with only the existing HTTP1.0-with/without-Host and obs-fold failures. Concurrent slow download/upload stress transferred167772160bytes,FD5->5,exit0,no sanitizer output. Earlier unexplained R5 upload reset remains unresolved; no production qualification inferred.
ReleaseSHA343a7c8fe2d0726a838886b7445f107666a0e08e98f43a34f1e1fc3c1a795802; ASANSHAa7a37205ff8a57318ad4159de8fcfb0f3d90c836a4c9d58ca95ec67dbef925ed; server sourceSHA988054bc347e748ac957347d0ac23a47b0f2edd6c1d93cefcc9a24de6339f783. Private correctness archiveSHA48a179510779a63438eb42df4241ed34ec5ffa3bc5e3df53391979a721383ace.

Completed9 uninterrupted diagnostic windows,three interleaved repeats of R8/R9/nginx;200connections,3s warmup+15s timed,verified1KiB HTTP1.1 keepalive responses,no TLS,matched request forwarding,local veth. ProxyCPU1;client+memory-originCPU0;UID10001/cap0/NNP/512MiB/noquota. Zero connect/read/write/status/payload/timeout errors,zero OOM. All request counts equal verified payload counts.

| Variant | Median RPS | p99 ms | Proxy CPU-s | Observed CPU us/request | RSS MB |
|---|---:|---:|---:|---:|---:|
|native-r8|42275.75|5.806|12.827606|20.185|2.101248|
|native-r9|42733.72|6.135|12.858750|20.101|2.105344|
|nginx|49287.44|5.504|14.965341|20.207|13.475840|

R9 vs R8:RPS+1.08%,CPU/request-0.41%,p99+5.67%(worse). Versus nginx:RPS-13.30%,CPU/request-0.52%,p99+11.46%(worse). No material speed improvement or nginx superiority established. CPU0 remains98.36–99.02% busy,so this is not a maximum-proxy-capacity test; closed-loop wrk also does not establish equal-offered-rate latency. Observer CPU includes the same small launch/summary scope. R9 retained for selected response-buffering semantics,not a performance-win claim. Large streamed replies may retain a sub4KiB tail until completion/full block; this is not exact Go buffer/flush equivalence. Timed origin normally emits the complete1KiB body at once,so the fragment syscall reduction is not assumed to explain aggregate results.

RawSHA b7f42bfe5f63e6c2a478b2fcf896dd8e410dda9664df5f2d9e3523a7df59fe10. Complete private benchmark archiveSHA d3017ba67bd119d66e15e0b56ad1381656c65af6052c2efa996e1937f1050373 includes configs,observer series,client traces/scripts and terminal evidence. PID288147 gone,all containers removed,18080/18081 closed;builder correctness processes terminal. No production change,push,publication,repository recreation or deployment. Goal ACTIVE. Local checkpoint recorded in Git; further HTTP semantics,independent load capacity and product integration remain open.


### 2026-10-10 — CPU/syscall diagnosis and R10 response-boundary service
Dedicated185 diagnostic evidence against unchanged R9 and nginx:10000 verified1KiB HTTP1.1 requests,100 sequential downstream connections,100requests/connection,explicit identity encoding and matched forwarding. Strace total61902syscalls in R9 versus70762nginx. R9:20000sendto/20200recvfrom/20202epoll_wait/400epoll_ctl;nginx:20000writev/20100recvfrom/20112epoll_wait/10000getsockopt/210epoll_ctl. Native made100 upstream connections,nginx10 through pooling. Fewer total syscalls already did not establish throughput superiority. Instrumented elapsed times must not be used as normal benchmark results.

Two preliminary attempts preserved separately:the first incorrectly required strace SIGINT exit0 instead of valid -2;the second tried10000requests on one socket and hit nginx keepalive close policy. Final common100requests/connection workload completed with every status/body verified. All tracer jobs/services terminal. Hardware cycles/instructions events unsupported by VM;software cpu-clock sampling available. Two6s/200connection wrk CPU profiles completed,error0/lostsamples0. Sampling includes workload perturbation and is diagnostic only. Kernel symbols are mostly address-only,nginx/shared-library symbols incomplete;current native executable retained and flat report resolves its symbols. Native sampled self fractions:pump5.53%,llhttp3.79%,http_buffer_append2.31%,memmove1.95%,next_field1.69%,service_head1.55%. Fractions are process samples,not attribution of the aggregate throughput gap. Profile archiveSHA b4f2834a2468787a6113bd48ab6c9b4b5f4eb0a33bf4fd2049a50910f6ff3bdc.

R10 narrowly removes repeated FIFO-head service from every header byte/body fragment. Service at response-message boundaries still checks local OPTIONS/Continue before a new origin reply;the FIFO head remains unchanged while an existing response is collected/parsed. Ordered response semantics and R9 sendable-prefix buffering retained. No header collector rewrite,extra runtime knob,product startup change or Xray modification.
Core ASan/UBSan/default17 pass;expanded38/41,only HTTP1.0-with/without-Host and obs-fold fail. Buffer timing8/8 per variant passes;slow transfer167772160bytes,FD5->5,exit0,no sanitizer output. Earlier R5 upload reset and broader HTTP semantics remain open. ReleaseSHA b042ec59d1c76793190bd38f2b5a5de9aad81dc9954990c4ef5f68439a6e6da2;ASANSHA5ca3f790434b8223094f9e470d333ab3d9c75e5ec1770698495226d8d85bb0b1;server sourceSHA592977045f15883e5cbe1b7ec87f8f9b73b4c0fd57d896c8b4c6b6c4ce032c9a. Correctness archiveSHA a3122c16c9e43076dbe8b4447bb54e4e7075469f5944a014d90e628cbb3fb251.
Dedicated R9/R10/nginx9-window uninstrumented comparison running. No performance gain claimed before terminal evidence. Normal Go Caddy/root image/native VPN/official Xray unchanged. No push,publication,recreated repository,production deployment. Goal ACTIVE.


### 2026-10-10 — R10 rejected after terminal comparison; current candidate remains R9
Completed9 uninterrupted diagnostic windows,three interleaved repeats R9/R10/nginx,200connections,3s warmup+15s timed,verified1KiB HTTP1.1 keepalive/noTLS/matched request forwarding/local veth. ProxyCPU1;client+memory-originCPU0;UID10001/cap0/NNP/512MiB/noquota. Every status/body verified,zero connect/read/write/status/payload/timeout errors and zero OOM.

| Variant | Median RPS | p99 ms | Proxy CPU-s | Observed CPU us/request | RSS MB |
|---|---:|---:|---:|---:|---:|
|native-r9|42008.11|6.012|12.909670|20.440|2.129920|
|native-r10|41647.53|6.345|12.635729|20.226|2.166784|
|nginx|48278.37|5.616|14.962738|20.459|13.434880|

R10 vs R9:RPS-0.86%,CPU/request-1.05%,p99+5.54%(worse). Versus nginx:RPS-13.73%,p99+12.98%(worse). No material throughput/latency improvement established. Reject the FIFO-boundary guard from the current candidate instead of accumulating an unproven optimization. Current local server restored byte-for-byte from commit059cf71;canonical builder source restored and rebuilding both modes. R10 source frozen privately as20261010-native-http-r10-boundary-frozen.c,sourceSHA592977045f15883e5cbe1b7ec87f8f9b73b4c0fd57d896c8b4c6b6c4ce032c9a;separate frozen Docker image/evidence remain.
CPU0 busy98.09–99.02%;proxy maximum capacity/equal-offered-rate latency still unproven,closed-loop wrk results diagnostic only. RawSHA bcc26d7710de1512c6fae77adcda4be0749b632e745d257409c17956c8b38cb9;complete benchmark archiveSHA9e227fb077c7a40743b9e60004e4eab8b20fb178b7a52a1f55641ff559a51abe. PID302788 terminal,containers removed;all profile/benchmark services stopped. Product Go Caddy/root image/native VPN/stock Xray unchanged;no publication,push,recreated repository or production deployment. Goal ACTIVE.
Next candidate should address measured header traversal/copy work with exact framing/forwarding/fragmentation coverage. Existing syscall counts exclude a simple excess-syscall explanation;observed service_head self fraction alone did not predict a useful aggregate improvement. Full HTTP semantics,integration,independent load capacity and new-image VPN qualification remain open.


2026-10-10 restoration verified:canonical builder releaseSHA343a7c8fe2d0726a838886b7445f107666a0e08e98f43a34f1e1fc3c1a795802 and ASANSHAa7a37205ff8a57318ad4159de8fcfb0f3d90c836a4c9d58ca95ec67dbef925ed match frozen R9 exactly;core assertions pass. Restored server Git blob363c61cb8307a4323f44c88773f4416905bc2aaa matches059cf71. Raw sourceSHA75cbcf6ef31e1c94fca14ab1d413fe0531c3515e5f597b670e6c3410cab374d8 uses Git LF instead of previous working-copy CRLF;no logical/source change. Final185 inspection:all benchmark/profile processes absent,Docker empty,18080/18081 closed.


### 2026-10-10 — R11 bounded Connection-nomination scans
Research HTTP header layer only. The existing validation pass records the first/last Connection field span. Outgoing-field nomination skips the search when absent and examines only that enclosing span when present,instead of traversing every unrelated header for every outgoing field. Multiple Connection fields separated by other headers remain supported;there is no extra heap allocation or configurable fast mode. TE-trailers first-pass policy is unchanged. Added request/response assertions for multiple case-insensitive separated Connection fields,fields nominated before/after that span,and preserved unrelated fields/TE without Connection. Existing parser/framing/forwarding validation retained. Normal Go Caddy/root image/native VPN/stock Xray unaffected.
Core ASan/UBSan/default17 pass;expanded38/41 with existing HTTP1.0-with/without-Host and obs-fold failures. Buffer timing8/8 per variant passes. Concurrent slow uploads/downloads167772160bytes,FD5->5,exit0,no sanitizer output. Earlier unexplained R5 upload reset remains open. ReleaseSHA203ea27d20d3fc60f694fffb9313783c291518c1f95a412c7a27cc43c6cd8f6a;ASANSHAba4b9cd68437add40db445aca5b61bb52752050c36a8dd7058a2ff554c681b5d;header sourceSHA b18fe7106e69c3bbb87e63b77cfaf60ba5cf25c4a8b5a7f8a49f181a53fdaa26. Evidence archiveSHA66b3fda7bc2ff7db3d7638d8f55b5b6eba1466b098eb0bdbac31c332ec7a2ca9 includes frozen R9 header source,current sources/test,actual mode manifests,network results and diagnostic binaries/runner.

New `header-benchmark.c` diagnostic measures process CPU for repeated framing/forwarding of the same requests/responses against frozen R9 code,using the same pinned parser/compiler. Twelve cases:request/response,4/64 unrelated fields,0/1/2 Connection fields;three interleaved repeats.200000iterations for4fields,10000for64fields. Process CPU excludes descheduled time on builder but this is not a network/VPN capacity benchmark. Full final wire bytes and total emitted lengths equal in every case;initial allocation amortized across iterations. The benchmark is not a general security or semantic verifier.

| Other fields | Connection fields | Request CPU change | Response CPU change |
|---|---|---:|---:|
|4|0|-32.71%|-37.68%|
|4|1|-19.57%|-20.32%|
|4|2|-14.54%|-11.04%|
|64|0|-89.10%|-91.31%|
|64|1|-86.89%|-88.46%|
|64|2|-41.96%|-42.89%|

These are isolated header preparation reductions,not end-to-end traffic or CPU improvements and not the requested overall30–40% VPN gain. Network9-window R9/R11/nginx comparison running;no throughput/latency claim before terminal evidence. No publication,push,recreated repository or production deployment. Goal ACTIVE.


Reproduce the isolated header diagnostic on Linux from this directory:

```sh
python3 build.py
cc -O3 -static -std=c11 -Wall -Wextra -Werror -I llhttp-9.4.3/include header-benchmark.c .build/release/native-http.o .build/release/api.o .build/release/http.o .build/release/llhttp.o -o .build/release/header-benchmark
.build/release/header-benchmark
```

For a comparison,compile the same diagnostic and parser objects with frozen R9 `native-http.c` from commit059cf71 as a separate object;do not replace current source during a running server/test. Alternate baseline/candidate order across three repeats and compare process CPU medians for identical cases. `wire_hex` and `wire_bytes` must match exactly. This diagnostic bypasses sockets,header collection,the event loop and Xray,and cannot establish VPN throughput or latency. No automatic product activation.


### 2026-10-10 — R11 terminal comparison and qualification limits
Completed9 uninterrupted diagnostic windows,three interleaved repeats R9/R11/nginx,200connections,3s warmup+15s timed,verified1KiB HTTP1.1 keepalive/noTLS/matched request forwarding/local veth. ProxyCPU1;client+memory-originCPU0;UID10001/cap0/NNP/512MiB/noquota. All status/payload counts verified,zero connect/read/write/status/payload/timeout errors and zero OOM.

| Variant | Median RPS | p99 ms | Proxy CPU-s | Observed CPU us/request | RSS MB |
|---|---:|---:|---:|---:|---:|
|native-r9|41572.66|6.141|12.783779|20.294|2.125824|
|native-r11|41660.40|6.278|12.801927|20.267|2.179072|
|nginx|49620.77|6.462|14.956536|20.101|13.426688|

R11vsR9:RPS+0.21%,CPU/request-0.13%,p99+2.23%(worse),observed RSS+2.50%. Versus nginx:RPS-16.04%,CPU/request+0.82%(worse),p99-2.85%. No material overall speed/CPU improvement or nginx superiority established. One nginx windowp9914.802ms;all individual results retained,median includes all three windows. p99 varies and this closed-loop fixture does not establish equal-offered-rate latency. CPU0 busy98.03–99.02%;maximum proxy capacity remains unknown. Observed RSS is not evidence of identical overall memory consumption;algorithm adds no heap buffer but process/page accounting varies.
Retain R11 for independently reproduced lower header-preparation CPU across all twelve cases with exact wire equality,not as an end-to-end performance victory. It is an optimization toward the broader goal,which remains unmet. No manual tuning knob added. Current source is R11;core assertions,selected network semantics and160MiB stress pass,HTTP1.0/obs-fold/full error/response semantics and prior R5 reset remain open. The experimental engine is not integrated into normal Caddy startup;unchanged Go Caddy/root image/native VPN/official Xray remain separate.
RawSHA89374fdc5cecabc8def18797d62e537883e95dcbf4b9fe07ecbf774b28c3a62f;complete benchmark archiveSHAeecc6e005acf85c72df04df9256606a87d6520fcc2c04ea328d412f5a934cc76 contains configs/observer series/client traces/scripts. PID305201 terminal,Docker empty;all jobs/services removed. No push,publication,recreated repository or production deployment. Goal ACTIVE.

## 2026-10-11 — R21 bounded HTTP/1.0 chunked-origin downgrade

The experimental HTTP engine now streams an uncompressed chunked-origin body to an HTTP/1.0 client as a close-delimited body. llhttp body callbacks append decoded payload to the existing downstream4KiB block; parser input is capped by remaining output capacity, so payload callbacks cannot overrun it. No whole-body buffer or additional heap I/O block is introduced. HTTP/1.1 raw chunk forwarding and the separate bounded gzip decoder remain unchanged. HEAD/no-body replies emit no decoded payload. The response version becomes HTTP/1.0; unknown-length bodies close even when the client requests keep-alive. Trailer declarations retain the actual Go Caddy behavior; chunk terminators and trailer values are not appended to the body. This is a compatibility step toward usable native HTTP, not a performance claim or ordinary Caddy integration.

New real-body differential probe `experimental/native-http/http10-chunked.py` compares status/version, independently verified body size/hash, EOF/errors and Content-Length/Transfer-Encoding/Trailer/Connection metadata against actual Go Caddy. Eight cases: empty,17bytes,32771bytes, announced trailers, byte-fragmented chunk syntax, keep-alive request, HEAD, and4MiB+31bytes with delayed reader/backpressure. Both ASAN/UB and static release pass8/8 against the control8/8. Frozen R15 release passes0/8 on the identical final probe; the new implementation passes. Existing core sanitizer assertions, default17/17, policy50/50, fixed HTTP/1.0 lifecycle6/6 and gzip18/18 per variant under both ASAN and release also pass. Native exit0 and empty sanitizer logs required. Probe startup now waits for actual listener readiness; an initial readiness failure and earlier fixture incorrectly rejecting the control's Trailer declaration are retained separately, not counted as implementation success.

Release SHA2567a5b00dd2af4b4bb2aa95e6e73642f52e955cff348a0d707ca0da04363bfc4eb; ASANe48de0fce6f152be5dfcce984cb2a824b8e35abfba5f42766136b6a9efab23a0; Go controla17d2e8abb931f44c1658f132b370a2f141cd7dd23d515c1b296cc311fc112e3. Pinned llhttp9.4.3, GCC13.3 and zlib1.3 unchanged. Private complete archive `20261011-native-http-chunked-r21-evidence.tar.gz` SHA2567be6febd6f28f3b9273d70b21c705e82f024aa173cee5d4416e7725aa20b8df2,18601493bytes; source/fixtures/binaries/build manifests/controls/all successful and failed attempts retained. Independent local audit verifies frozen source and binary hashes, exact payload digests/framing/lifecycle, negative control and regression terminal/result counts. All owned processes gone on build host132. No competing work on dedicated185 during its measurements.

Research engine remains outside normal startup/root image; no runtime image replacement or performance transfer from R20. Full HTTP/1.0/interim/no-body/trailer edge semantics, small decoded gzip Content-Length behavior, TLS/routing/logging/reload integration, robust HTTP performance against nginx, wider ordinary-node configurations and maximum capacity/WAN remain unqualified. No push, repository recreation, publication or production/backend changes; the full goal is active.


## 2026-10-11 — R26 bounded gzip trailer forwarding

The experimental HTTP engine now preserves declared and unannounced trailers when it automatically decodes a chunked gzip origin response. Previously it verified the decoded body but discarded both trailer declarations and values. New raw-wire differential probe `experimental/native-http/gzip-trailers.py` proves that gap: frozen R21 release passes0/12 while actual Go Caddy passes12/12. Both new static release and ASAN/UB pass12/12 against the same control. Cases cover declared and unannounced trailers, repeated values, byte-fragmented trailer syntax, empty decoded bodies, a3073-byte trailer value and concatenated gzip members; each runs sequentially and in a six-request pipeline. The probe parses real downstream chunk frames/trailers and independently checks decoded SHA256, trailer values and normalized declarations. No throughput claim follows from a compatibility probe.

Only compressed chunked responses install the trailer parser callbacks, after initial headers. Reset restores the ordinary parser settings, avoiding new header callbacks on the ordinary request/response path. Existing canonical-header storage is reused for a bounded4094-byte normalized trailer block. After successful gzip completion, the existing partial header writer emits the zero chunk, trailers and final CRLF before resetting the parser/admitting the next reply. No full-body storage, extra I/O block, user setting or change to the native VPN relay is added. Full arbitrary/invalid trailer-field and exact raw-limit equivalence remains unqualified; this change establishes the tested valid trailer behavior.

Core sanitizer assertions pass. Existing default17/policy50/fixed HTTP1.0six checks pass, HTTP1.0 chunked downgrade8/8 under each release and ASAN, and previous gzip suite18/18 under each release and ASAN (including compressed/plain/compressed pipeline, malformed streams and slow-reader/EOF backpressure). Native processes exit0 with empty sanitizer logs. Initial fixture used an8193-byte trailer value, which the Go control rejects as suspiciously long; that failed fixture/log remains in the private archive. The final valid comparison uses3073bytes and does not mislabel the control's size limit as a candidate failure.

Release SHA256bdff3af68123173259ae3a1eb9cc6a4fdd99e3edb83b3c940337cd1de010627d; ASAN4e6c287aaebde4805555dd0d7da023def0ecba1f8feba21f597c68bb39abda2a; pinned llhttp9.4.3/GCC13.3/zlib1.3 unchanged. Archive `20261011-native-http-trailers-r26-evidence.tar.gz` SHA2568af2c2bd5f15b324481cf1ee35ebd52ee910ea609a1e1b29abb135bdb3264976,18644006bytes. Independent local audit verifies all source/ELF/build identities, actual-control hash, complete result matrices, payload hashes/trailer values, frozen negative control, initial failed fixture and regression counts. All owned build-host132 jobs terminal before archive/transfer. Dedicated185 R25 VPN measurement remains isolated and active, PID411256, last observed4/18windows completed.

The native HTTP engine remains research-only, outside ordinary startup and the retained complete image12ce. No performance result transfers from R11 or frozen VPN images. Full HTTP/trailer/status edge semantics, TLS/H2/H3/routing/logging/reload integration, HTTP superiority against nginx, ordinary-node configurations and maximum capacity/WAN remain open. No push, repository recreation, publication, production deployment or stock-Xray change; full goal ACTIVE.


## 2026-10-11 — R27 byte collector candidate, private pending dedicated A/B

A private candidate removes the external `http_buffer_append` call for each incoming HTTP header byte when the existing allocation already has capacity. Growth still goes through the same bounded allocator; byte order, every terminator check, parser/forwarding behavior, response batching, event-loop fairness and user configuration remain unchanged. This differs from the rejected R6 block-collection path: it does not collect a larger input batch or change dispatch boundaries. No extra buffer or setting is added. Product HTTP source remains committed R26 and native VPN source/image remain unchanged.

Private server source SHA256935944a2e2519f1d0134e7c4073edd501e495f2009e417d10a6b72d51127debb versus baseline R26fe00a7dd4d3fbf983415bd3c6d02b06395f3aa0792a1cf91921b3290ca7d3120. Same GCC13.3/pinned parser/zlib. Release ELF27e7508c9d1b52f86d187d3c622d679cf4f31054feb279a24504931d7089973c; ASAN2308f7f241567e54b5b8f4a7317130361830cfa41df1e18a7422b5d2f621a274. Core sanitizer assertions and default17/policy50/fixed HTTP1.0six/chunked HTTP1.0eight per release+ASAN/gzip18 per release+ASAN/trailer12 per release+ASAN all pass. Buffering policy8/8 per variant remains intact. Concurrent upload/download verifies167772160bytes, FD5->5, exit0, empty sanitizer log.

A real-network header growth probe tests total header sizes511/512/513/1023/1024/1025/4095/4096/4097/65535bytes, each unfragmented and split into127-byte writes with separately delivered CRLFCRLF. Origin independently hashes the forwarded X-Probe value. Actual Go Caddy passes20/20 valid cases; candidate release and ASAN each pass those20 and a native-only1048577-byte rejection with431 and no origin dispatch. That rejection checks the native's existing1MiB bound and is not proof of equal Go header-limit policy. The first qualifier's buffering invocation used an incorrect CLI flag and stopped after eleven successful steps; its failure/driver/log remain archived. Only that unexecuted buffering check was rerun with the correct `--candidate --check`, after the original process exited; no candidate code or successful test was changed.

Shared build-host132 diagnostic then runs twelve interleaved windows,3repeats ×4/64other fields ×baseline/candidate, each10000verified1KiB responses over a persistent connection after500warmup requests. The proxy's `/proc/PID/schedstat` runtime excludes client/origin process CPU; all run on the shared single available CPU. Paired CPU changes for4fields:−3.76%,−6.09%,−4.39% (median−4.39%);64fields:−3.70%,−8.30%,−2.38% (median−3.70%). These are diagnostic leads, **not dedicated-host performance, maximum capacity, HTTP/nginx superiority or the requested overall VPN gain**. Stored scheduler deltas lack raw before/after counters, so this dataset cannot serve as the final resource gate. Next comparison must freeze raw counters and full matched-load evidence on dedicated185 after the existing VPN series ends; do not rerun this builder test to obtain better figures.

Complete private archive `20261011-native-http-collector-r27-evidence.tar.gz` SHA2568bc8ca18ad021371171aabe60663b6e5428eb5699987f129dca11f48433faf33,18671027bytes, independently audited for baseline Git218a235 identities, candidate source/ELFs, fixture/driver bytes, result matrices, payload hashes, growth bounds, backpressure/FD cleanup and recorded CPU arithmetic. All132 owned qualification/diagnostic processes terminal and cleaned before archive/transfer. Candidate stays private pending dedicated A/B; no automatic integration from a synthetic or builder-only improvement. Dedicated185 full R25 VPN series PID411256 remains live, latest8/18windows; retain host isolation. No push/publication/recreated repository/deployment/production/backend change. Full goal ACTIVE.


2026-10-11: paced benchmark instrumentation now supports measured-only resource windows and raw per-request latency evidence. See [HTTP_WINDOW.md](../../benchmarks/HTTP_WINDOW.md). New five-case window and existing five-case schedule checks pass; this verifies the generator, not native HTTP or nginx superiority. R27 collector remains private pending dedicated A/B; native HTTP is still research-only.


## 2026-10-11 — R29 dedicated HTTP comparison; R27 collector not integrated

Full12×20s/3repeat/4variant5000RPS component-only HTTP series terminal and independently audited after owned cleanup. All payload/origin/raw CPU/timing/security/memory evidence checks pass. Baseline native HTTP uses approximately9–11% less cgroup CPU/request than nginx, but scheduled/service p99 improve only1/3, so broad superiority fails. Private R27 collector CPU changes versus baseline+1.21%,−0.98%,−1.40%; RSS/cgroup memory changes have mixed signs. Reject integration; product HTTP remains committed R26 and root image12ce unchanged. Full all-window tables, raw evidence, preserved Go Caddy slow repetitions and limitations: [HTTP_RESOURCE_COMPARISON.md](../../docs/HTTP_RESOURCE_COMPARISON.md).

Client/origin CPU aggregate headroom passes (core0 busy19.3–45.1%, steal0), but direct-origin queue p99=1.243ms at0.2ms offered spacing. No maximum-capacity or proxy-only tail attribution claim. Go control first repeat scheduled p99=199.716ms remains included; its cause is unproven. Initial local audit wrongly required20s sampling for5s calibration; original auditor/failure preserved, only its per-window duration accounting corrected. Archivec1b73090d7745bf37de7a00c07b47f2ea4ce22f810da49701773931e4eb25b75,12277906bytes; all raw before/after counters and per-index latencies retained. This supersedes the live R29 checkpoint. No runtime source integration, stock-Xray/production change, push, publication, repository recreation or deployment. Full goal ACTIVE; HTTP integration/compatibility/performance and auxiliary tails remain open.


## TLS HTTP/1.1 worker count

The managed research runtime starts two independent SO_REUSEPORT listeners
for TLS HTTP/1.1 when GOMAXPROCS is greater than one, matching the existing
HTTP/2 worker policy. A one-CPU process still starts one worker. Plaintext
HTTP is unchanged. This count is selected at startup and retained across
backend and certificate reloads. Existing TLS connections drain on their
original worker while new connections use the replacement group.

On Linux, set BEDOLAGA_HTTP_TLS_TEST_BINARY to the qualified native-http-tls
executable to run the real one- and two-worker lifecycle regression. It
checks that every worker accepts TLS connections, that keep-alive requests
survive certificate replacement, that new connections receive the new
certificate, and that shutdown releases the listener. Run the vpnruntime
tests with native_http_research, and separately with both
native_http_research and native_http_controller. The minimal controller
rejects reloads that require unsupported in-process Go applications;
the full runtime retains those applications.


## Paused fixed-length origin regression

After building the 64 KiB TLS profile, run:

~~~sh
python3 tls-origin-pause.py ./native-http-tls-release-buffer65536
~~~

This Linux fixture requires Python 3 and the OpenSSL command-line tool.
It creates a private test certificate and a local origin. Four cases pause
after headers alone, after a 4 KiB prefix of a 32 KiB reply, and after a
4 KiB partial block at the start or after 128 KiB of a 2 MiB reply.
All replies use a known Content-Length. The test
requires prompt delivery without additional origin bytes, verifies the
complete body with SHA-256, and reuses the TLS connection. A proxy
that withholds either prefix fails by timeout. This complements the larger
slow-reader and certificate-reload regressions; it is not a throughput test.

## Mixed small and large replies under TLS backpressure

~~~sh
python3 tls-mixed-pressure.py ./native-http-tls-release-buffer65536
~~~

This Linux fixture uses the same Python 3 and OpenSSL prerequisites. Sixteen
keepalive clients alternate verified 1 KiB and 512 KiB replies while four
slow clients leave 32 MiB responses unread. Fast clients must continue to
make progress while the origin remains blocked. Two slow connections are
then aborted and two are read completely; fast clients repeat the size
transitions on their existing TLS connections. All 256 fast responses and
both completed large responses are checked with SHA-256. This checks
ownership, connection retirement, and progress across changing response
sizes; it does not measure throughput, peak memory, or a latency percentile.
