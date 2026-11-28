# Experimental HTTP/2 reverse proxy

This Linux prototype listens on IPv4 loopback and accepts HTTP/2 over TLS 1.3.
It sends requests to one HTTP/1.1 loopback origin. It uses a pool of up to
64 origin connections with one outstanding request per connection. nghttp2
handles HTTP/2 multiplexing, libevent handles socket I/O, and llhttp parses
origin responses. A shared timer enforces a five-second deadline per origin
request until headers arrive, then checks for five seconds without incoming
data every 250 ms. Time spent waiting for a client's HTTP/2 flow-control
window does not count toward the origin deadline. Request headers retain the
nghttp2 buffers while the stream collects the request, then release them after
serializing the upstream headers or closing the stream. Short requests without
a buffered body can write directly to an idle, established origin connection
when its output queue is empty. A partial write or temporary failure queues
the remaining bytes through the existing bufferevent.

The worker streams origin replies and pauses origin reads when a stream's
queued body reaches 64 KiB. It resumes reads at 32 KiB and holds the origin
slot until queued data drains. GET and HEAD are bodyless. POST, PUT, PATCH
and DELETE can carry up to 64 KiB. The worker buffers each upload before
sending it with one computed Content-Length. Up to 64 uploads can buffer
at once, with 16 per HTTP/2 connection. An oversized body receives 413 and
a full upload buffer pool receives 503. Uploads with trailers, protocol
upgrades and Expect handling are outside this profile. The experimental
[VPN controller integration](../../docs/NATIVE_HTTP_RUNTIME_RESEARCH.md#experimental-managed-http2)
uses one file-backed certificate and an inherited listener. The worker
supports standby, pause, resume and drain with HTTP/2 GOAWAY.

Responses with a Content-Length above 64 KiB are grouped into HTTP/2 DATA
frames of up to 16 KiB, within the peer's flow-control window. The worker
arms a one-millisecond timer when a partial batch is available and sends
any remainder as soon as the response ends.

## Build and test

With development packages for OpenSSL, nghttp2 and libevent installed on Linux,
set `LLHTTP_SRC` to the unpacked llhttp 9.4.3 release directory.

```sh
for unit in api http llhttp; do
  cc -O3 -I"$LLHTTP_SRC/include" -c "$LLHTTP_SRC/src/$unit.c" -o "$unit.o"
done
cc -O3 -std=c11 -Wall -Wextra -Werror \
  -I"$LLHTTP_SRC/include" \
  $(pkg-config --cflags libevent_openssl libnghttp2 openssl) \
  native-http2.c api.o http.o llhttp.o -o native-http2 \
  $(pkg-config --libs libevent_openssl libnghttp2 openssl)
```

The benchmark build used statically linked libevent 2.1.12 and nghttp2 1.68.0
with dynamically linked OpenSSL 3.5.5.

```sh
./native-http2 18443 18081 cert.pem key.pem
```

Run `go build -o smoke smoke.go` and
`./smoke ./native-http2 cert.pem key.pem` in a private Linux network namespace
with CPU 5 available. The certificate must have an IP SAN for `127.0.0.1`.
The smoke test starts its own origin and verifies forwarded addresses, origin
connection reuse, HEAD and error status, bounded uploads, invalid framing, stream reset,
fragmented headers, chunked and close-delimited bodies, truncated replies,
the origin deadline, and HTTP/1.1 negotiation rejection. It also keeps an
upload open while other streams on the same connection replace dynamic HPACK
entries, then checks the retained request headers at the origin.

To exercise short writes and transient send errors on the origin connection,
build the Linux test interposer and repeat the same smoke checks.

```sh
cc -shared -fPIC -O2 -Wall -Wextra -Werror origin-write-fault.c -ldl -o origin-write-fault.so
LD_PRELOAD="$PWD/origin-write-fault.so" ./smoke ./native-http2 cert.pem key.pem 2>origin-write-fault.log
for fault in partial eagain eintr; do
  rg -q "^origin_direct_test=$fault$" origin-write-fault.log || exit 1
done
```

## Linux build with bounded upstream reads

The R490 research image links Libevent 2.1.13 with [the socket read patch](libevent-linux-read.patch).
Linux socket bufferevents read up to 16 KiB in one call, subject to the
existing read watermark. The patch removes the separate FIONREAD call.
HTTP/2 flow control and the origin's backpressure limits still apply.

Use the official Libevent 2.1.13 source archive and verify its SHA-256 before
extracting it. Set `LIBEVENT_SRC` to the extracted directory. The build uses
the llhttp objects built above and the same nghttp2 and OpenSSL dependencies.
[Libevent 2.1.13 release](https://github.com/libevent/libevent/releases/tag/release-2.1.13-stable)

```sh
printf '%s  %s\n' f7e9383b8c0baa81b687e5b5eecc01beefaf1b19b64151d95ed61647fe7a315c \
  libevent-2.1.13-stable.tar.gz | sha256sum --check
patch -d "$LIBEVENT_SRC" -p1 < libevent-linux-read.patch
patch -d "$LIBEVENT_SRC" -p1 < libevent-tls-retry.patch
cmake -S "$LIBEVENT_SRC" -B "$LIBEVENT_SRC/build" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_POLICY_VERSION_MINIMUM=3.5 -DEVENT__LIBRARY_TYPE=STATIC \
  -DEVENT__DISABLE_TESTS=ON -DEVENT__DISABLE_REGRESS=ON \
  -DEVENT__DISABLE_BENCHMARK=ON -DEVENT__DISABLE_SAMPLES=ON
cmake --build "$LIBEVENT_SRC/build" --target event_core_static event_openssl_static

cc -O3 -std=c11 -Wall -Wextra -Werror \
  -I"$LLHTTP_SRC/include" -I"$LIBEVENT_SRC/build/include" -I"$LIBEVENT_SRC/include" \
  $(pkg-config --cflags libnghttp2 openssl) \
  native-http2.c api.o http.o llhttp.o -o native-http2 \
  "$LIBEVENT_SRC/build/lib/libevent_openssl.a" "$LIBEVENT_SRC/build/lib/libevent_core.a" \
  $(pkg-config --libs libnghttp2 openssl) -pthread
```

For performance tests, use the fixed-connection HTTP/2 workload in
[`benchmarks/HTTP_TOOL.md`](../../benchmarks/HTTP_TOOL.md).

## Linux build with a smaller HTTP/2 frame buffer

The HTTPS/2 worker tells nghttp2 how much DATA it needs for a completed small
response. Streaming responses and batched bodies retain the 16 KiB DATA limit.
nghttp2 still applies the peer's frame size and connection and stream windows.

To use the smaller initial frame buffer, link this worker with a private static
build of [nghttp2 1.68.0](https://github.com/nghttp2/nghttp2/releases/tag/v1.68.0).
Use the ZIP source snapshot for tag `v1.68.0`, verify its checksum, and set
`NGHTTP2_SRC` to the extracted directory. This build also uses the llhttp objects
and patched Libevent from the previous section.

```sh
printf '%s  %s\n' 629d33e6566327587d7f26c7663403963820a745452e8d72fc44468b69783981 \
  nghttp2-v1.68.0.zip | sha256sum --check
patch -d "$NGHTTP2_SRC" -p1 < nghttp2-lazy-frame-buffer.patch
cmake -S "$NGHTTP2_SRC" -B "$NGHTTP2_SRC/build" -DCMAKE_BUILD_TYPE=Release \
  -DENABLE_LIB_ONLY=ON -DBUILD_SHARED_LIBS=OFF -DBUILD_STATIC_LIBS=ON \
  -DBUILD_TESTING=OFF -DENABLE_DOC=OFF
cmake --build "$NGHTTP2_SRC/build" --target nghttp2_static

cc -O3 -std=c11 -Wall -Wextra -Werror \
  -I"$LLHTTP_SRC/include" -I"$LIBEVENT_SRC/build/include" -I"$LIBEVENT_SRC/include" \
  -I"$NGHTTP2_SRC/lib/includes" -I"$NGHTTP2_SRC/build/lib/includes" \
  $(pkg-config --cflags openssl) \
  native-http2.c api.o http.o llhttp.o -o native-http2 \
  "$LIBEVENT_SRC/build/lib/libevent_openssl.a" "$LIBEVENT_SRC/build/lib/libevent_core.a" \
  "$NGHTTP2_SRC/build/lib/libnghttp2.a" $(pkg-config --libs openssl) -pthread
```

Run `python3 managed-smoke.py ./native-http2` in the same isolated setup
to test listener handoff, SNI checks, certificate replacement and active
stream completion. It also verifies a byte-checked 8 MiB response through a
small HTTP/2 window, a concurrent stream on the same connection, and
upstream cancellation. A gated origin checks delivery of a partial frame
before the origin supplies the rest of the response. The test generates its
own certificates.

On Linux the worker requests Libevent's epoll changelist. During drain it
disables the listener and lets the event loop apply the removal before closing
its descriptor. The managed smoke test checks the old worker's epoll state while
the controller still holds the listener and an old response is in flight.

## Exact TLS write retries

Apply [libevent-tls-retry.patch](libevent-tls-retry.patch) to Libevent
2.1.13 before building its OpenSSL backend. evbuffer_peek may return more
bytes than requested when the first chain grows. After SSL_write returns
WANT_READ or WANT_WRITE, the retry must preserve both content and length;
SSL_MODE_ACCEPT_MOVING_WRITE_BUFFER only permits a different address.
The patch pulls up exactly the pending length on retries. Ordinary writes
retain the original path. See the [OpenSSL API contract](https://docs.openssl.org/3.5/man3/SSL_write/).

~~~sh
patch -d "$LIBEVENT_SRC" -p1 < libevent-tls-retry.patch
# Rebuild event_openssl_static and relink the worker as described above.
cc -O2 -shared -fPIC $(pkg-config --cflags openssl) \
  tls-write-pressure.c -ldl -o pressure.so
~~~

Run the following inside a private Linux network namespace with CPU 5
available, a bounded cgroup, Python 3 and the openssl command installed:

~~~sh
cat > pressure-worker <<'SH'
#!/bin/sh
exec env LD_PRELOAD="$PWD/pressure.so" "$PWD/native-http2" "$@"
SH
chmod +x pressure-worker
python3 tls-write-pressure.py ./pressure-worker
~~~

The test streams 32 MiB of indexed blocks, pauses client reads for one
second with enough HTTP/2 flow-control credit, verifies SHA-256, then
checks another request on the same connection and GOAWAY. The observer
sets SO_SNDBUF to 16 KiB (Linux reports 32 KiB) and verifies real TLS retries.
Accept only a complete stream with nonzero WANT_WRITE and completed
byte-exact retries, and zero pending writes. The unpatched backend fails
this test when the queued chain grows.

For static AWS-LC, LD_PRELOAD cannot intercept the linked TLS functions.
Compile only bufferevent_openssl.c with
-DSSL_write=__wrap_SSL_write -DSSL_get_error=__wrap_SSL_get_error,
compile tls-write-pressure.c with -DSTATIC_AWSLC against the same TLS
headers, and link both objects with the worker and static libraries.
Run the Python test against that separate instrumented executable.
Do not apply those aliases to the observer itself or to normal binaries.
These assertions test correctness; instrumentation and the socket limit
are excluded from performance measurements. Each TLS backend and worker
must be compiled with its own matching TLS headers and libraries.

## Optional adaptive streaming profile

The optional profile has unresolved regressions under mixed VPN/HTTPS load
and is disabled by default.

This separate Linux amd64 research profile retains the normal worker source
and the exact-retry fix above. Apply its additional patches in this order:

~~~sh
# Start after libevent-linux-read.patch and libevent-tls-retry.patch.
patch -d "$LIBEVENT_SRC" -p1 < libevent-linux-read64.patch
patch -d "$LIBEVENT_SRC" -p1 < libevent-tls-record-coalesce.patch
# Use a separate worker source copy/build directory.
patch -p1 < native-http2-adaptive-read.patch
~~~

Origin requests start with a 16 KiB read watermark and maximum single read.
A non-HEAD response with Content-Length above 64 KiB enables 64 KiB reads.
Reused connections reset to 16 KiB for the next response. The response-body
and client-output watermarks stay bounded; unknown-length bodies keep the
original read size. Bulk reads can increase resident memory, which must be
measured with the complete service process set.

The TLS backend joins available output up to one 16 KiB plaintext record
without waiting for new bytes. Pending writes retain their exact saved length
and content. The worker caps DATA payloads at 16,375 bytes so the nine-byte
HTTP/2 frame header fits with the payload inside a 16 KiB TLS plaintext record.
Build a private Libevent core/OpenSSL backend and relink the patched worker;
do not reuse an unpatched system Libevent.

For the managed smoke fixture, set the expected DATA maximum explicitly:
the original control uses 16,384, the adaptive worker 16,375:

~~~sh
BEDOLAGA_EXPECTED_FRAME=16375 python3 managed-smoke.py ./native-http2-awslc
~~~

Preserve the
stream checksum, cancellation, partial-flush, certificate, drain and exact
TLS retry checks when selecting a different frame profile. No performance
claim applies to an untested cipher, traffic mix, hardware or fallback route.

## AWS-LC backend build

The conservative AWS-LC build uses the normal worker source and only the
base libevent-linux-read.patch and libevent-tls-retry.patch. Leave the three
adaptive streaming patches unapplied. It keeps 16 KiB origin reads and
16,384-byte DATA payloads; it does not enable TLS output coalescing.
Use a separate dependency tree/build directory when switching profiles.
The same build commands also support the optional profile after its three
additional patches have been applied; a binary filename does not select it.

The evaluated TLS backend is static AWS-LC v5.15.0, pinned commit
4378134b6206a0a0fa62f31367d0729ca0780e4c. Compile the worker and TLS backend
with the matching AWS-LC headers. The non-TLS Libevent core, llhttp and
nghttp2 remain private static dependencies. Build the C worker as C,
then link with the C++ driver and the same C++ runtime used to build AWS-LC.
TLS aliases and the pressure observer belong only in separate test binaries.

For a native Linux build, set AWS_LC_SRC/AWS_LC_BUILD to the pinned source
and a separate build directory. Verify the source archive before extracting:
SHA-256 31b05a63518b1e16f00703875d31fbf789a17a6b1b15ec45eabc82bc7d0540f3.
The archive used here is the upstream GitHub API tarball for that release.
Set LIBEVENT_BUILD to the already-configured patched Libevent build,
NGHTTP2_SRC/NGHTTP2_BUILD to the private nghttp2 source/build, and LLHTTP_SRC
as above. Use one matching C/C++ toolchain for all libraries.

~~~sh
cmake -S "$AWS_LC_SRC" -B "$AWS_LC_BUILD" \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
  -DBUILD_TESTING=OFF -DBUILD_TOOL=OFF -DDISABLE_GO=ON -DDISABLE_PERL=ON
cmake --build "$AWS_LC_BUILD" --target ssl crypto --parallel 4

# Build the selected Libevent core. Compile its TLS backend separately
# so it cannot accidentally use the system OpenSSL headers.
cmake --build "$LIBEVENT_BUILD" --target event_core_static --parallel 4
cc -O3 -DNDEBUG -DHAVE_CONFIG_H -D_GNU_SOURCE -fno-strict-aliasing \
  -I"$AWS_LC_SRC/include" -I"$LIBEVENT_SRC" -I"$LIBEVENT_SRC/include" \
  -I"$LIBEVENT_BUILD" -I"$LIBEVENT_BUILD/include" \
  -c "$LIBEVENT_SRC/bufferevent_openssl.c" -o tls-backend.o
cc -O3 -std=c11 -Wall -Wextra -Werror \
  -I"$AWS_LC_SRC/include" -I"$LIBEVENT_SRC/include" \
  -I"$LIBEVENT_BUILD/include" -I"$LLHTTP_SRC/include" \
  -I"$NGHTTP2_SRC/lib/includes" -I"$NGHTTP2_BUILD/lib/includes" \
  -c native-http2.c -o worker.o
c++ worker.o tls-backend.o api.o http.o llhttp.o \
  "$LIBEVENT_BUILD/lib/libevent_core.a" "$NGHTTP2_BUILD/lib/libnghttp2.a" \
  "$AWS_LC_BUILD/ssl/libssl.a" "$AWS_LC_BUILD/crypto/libcrypto.a" \
  -lpthread -ldl -o native-http2-awslc
~~~

Run the conservative worker through the same canonical fixtures:

~~~sh
python3 managed-smoke.py ./native-http2-awslc
go build -o smoke smoke.go
./smoke ./native-http2-awslc cert.pem key.pem
~~~

Use the certificate requirements described above. Also run the real
socket-pressure fixture with a separately instrumented AWS-LC backend;
normal binaries must contain no test aliases. The conservative fixture uses
the default 16,384-byte DATA maximum. Keep the original cipher and TLS
versions explicit in performance comparisons.

Keep the upstream AWS-LC LICENSE and NOTICE with distributed images:
add --tls-license-directory "$AWS_LC_SRC" to the research OCI packager's
existing arguments. Keep the pinned dynamic TLS runtime required by the
separate legacy native-http-tls worker. The optional license argument
does not change existing images when omitted.

## Constructor failure ownership

Libevent 2.1.13 consumes SSL on a failed socket-backed constructor when
BEV_OPT_CLOSE_ON_FREE is set. The caller closes the accepted descriptor
and releases its client state without freeing SSL again.

The test shim models that constructor failure and records duplicate caller
free attempts without actually corrupting the heap. Use the same TLS headers
and libraries as the normal worker. For a system OpenSSL build:

~~~sh
cc -O2 -std=c11 -Wall -Wextra -Werror -I"$LLHTTP_SRC/include" \
  $(pkg-config --cflags libevent_openssl libnghttp2 openssl) \
  -Dbufferevent_openssl_socket_new=bedolaga_test_socket_new \
  -DSSL_free=bedolaga_test_SSL_free -c native-http2.c -o constructor-worker.o
cc -O2 -std=c11 -Wall -Wextra -Werror \
  $(pkg-config --cflags libevent_openssl openssl) \
  -c tls-constructor-fault.c -o constructor-fault.o
cc constructor-worker.o constructor-fault.o api.o http.o llhttp.o \
  $(pkg-config --libs libevent_openssl libnghttp2 openssl) -o constructor-worker
python3 tls-constructor-failure.py ./constructor-worker
~~~

Run in the private Linux test namespace with CPU 5 available, as for the other
fixtures. The script requires one injected failure, a rejected TLS handshake,
zero duplicate free calls and a graceful worker exit. An optional --old-worker
control must record one duplicate attempt. Keep the aliases and shim out of
normal/performance binaries. This fixture targets the socket-backed worker;
filtered TLS transports have their own ownership checks.

## Constructor allocation failures

Apply [libevent-tls-constructor-cleanup.patch](libevent-tls-constructor-cleanup.patch)
after the exact TLS retry patch, then rebuild the backend. Partial common
initialization releases its buffers directly. Later failures preserve a valid
finalizer argument, release SSL once and leave the failed constructor's socket
descriptor with the caller. Output-callback and handshake event-registration
allocation failures propagate to the caller.

[tls-constructor-alloc-test.c](tls-constructor-alloc-test.c) calls the actual
socket constructor with Libevent allocation hooks. Each process fails one
allocation and checks SSL ownership, socket closure, allocation cleanup and
descriptor count. An SSL-free observer calls the real TLS library; it does
not replace the constructor. Build this observer into a separate test backend
only. For a system OpenSSL build, using the same pinned Libevent tree/config:

~~~sh
cc -O2 -std=c11 -DSSL_free=bedolaga_ctor_SSL_free \
  -I"$LIBEVENT_SRC" -I"$LIBEVENT_SRC/include" \
  -I"$LIBEVENT_BUILD" -I"$LIBEVENT_BUILD/include" \
  $(pkg-config --cflags openssl) \
  -c "$LIBEVENT_SRC/bufferevent_openssl.c" -o ctor-backend.o
cc -O2 -std=c11 -UNDEBUG -I"$LIBEVENT_BUILD/include" \
  -I"$LIBEVENT_SRC/include" $(pkg-config --cflags openssl) \
  -c tls-constructor-alloc-test.c -o ctor-test.o
cc ctor-test.o ctor-backend.o "$LIBEVENT_BUILD/lib/libevent_core.a" \
  $(pkg-config --libs openssl) -pthread -o ctor-test
ulimit -c 0
for close in 0 1; do
  points=$(./ctor-test -1 "$close" 0 | python3 -c \
    'import json,sys; print(json.load(sys.stdin)["attempts"])')
  for point in $(seq 0 $((points - 1))); do
    ./ctor-test "$point" "$close" 0 || exit 1
  done
  ./ctor-test -1 "$close" 1 || exit 1
done
~~~

Repeat with the pinned AWS-LC headers and static libraries, using the C++
linker as above. Run in the isolated test namespace with a bounded timeout.
The tested contract covers socket-backed accepting connections with options
zero or CLOSE_ON_FREE, observed Libevent allocations and a post-initialization
error. It does not cover every TLS-library allocation, filtered transport or
threadsafe configuration. Keep the allocation hooks and free observer out of
normal/performance binaries. After relinking the normal backend, run the Go,
managed-lifecycle and real TLS-pressure fixtures as well.

## Optional Linux socket BIO patch

[aws-lc-linux-socket-io.patch](aws-lc-linux-socket-io.patch) is a separate
research option for the pinned AWS-LC source above. It does not enable the
adaptive streaming profile. The upstream socket BIO reads and clears SO_ERROR
before every socket read and write. On Linux the patch clears errno instead,
matching the conventional socket I/O pattern used by
[OpenSSL](https://github.com/openssl/openssl/blob/openssl-3.5.5/include/internal/sockets.h).
The read/write result and existing retry classification report failures;
a pending asynchronous socket error is left for the actual I/O operation.
Other platforms retain the upstream behavior. Connect and datagram BIOs
are unchanged.

Apply this option in a separate AWS-LC source/build tree before building the
ssl and crypto libraries, then relink the worker using the commands above:

~~~sh
patch -d "$AWS_LC_SRC" -p1 < aws-lc-linux-socket-io.patch
~~~

The Linux regression fixture uses real loopback TCP sockets. It verifies
read/write backpressure and retry flags, byte-exact draining, an interrupted
blocking read, FIN, a pending reset and an invalid descriptor. Keep assertions
enabled when compiling the test:

~~~sh
cc -O2 -std=c11 -Wall -Wextra -Werror -UNDEBUG \
  -I"$AWS_LC_SRC/include" -c tls-socket-io-test.c -o socket-io-test.o
c++ socket-io-test.o "$AWS_LC_BUILD/crypto/libcrypto.a" \
  -lpthread -ldl -o socket-io-test
./socket-io-test reset
~~~

An unmodified AWS-LC control can run the same fixture with the argument eof;
that control demonstrates consumption of the pending reset before the read.
The patched build must pass reset. Run the canonical Go and managed worker
fixtures and the separate real TLS-pressure observer after relinking. Test
aliases and observers do not belong in normal or performance binaries.

This option has not completed full mixed-load release qualification.

## Optional bulk origin reads

[native-http2-bulk-origin-read.patch](native-http2-bulk-origin-read.patch)
is a separate option applied to the canonical worker source. It raises
origin reads to 64 KiB after headers identify a non-HEAD response with a
Content-Length above 64 KiB. New connections begin at 16 KiB. Reusing a
connection after bulk mode restores the 16 KiB limit for the next request;
ordinary small-response reuse skips redundant limit setters.

Start from the conservative build in a separate source/build tree, with
libevent-linux-read.patch and libevent-tls-retry.patch already applied.
Apply libevent-linux-read64.patch after the base read patch, then apply
native-http2-bulk-origin-read.patch to the canonical worker source.
Build the worker with that Libevent core and the exact
TLS retry backend described above. The Linux socket BIO option can be
applied independently. This profile keeps the default 16,384-byte DATA
maximum and existing TLS record assembly. Use it as an alternative to the
older native-http2-adaptive-read.patch profile, which also changes framing
and record batching.

The Go smoke fixture explicitly alternates known-length 512 KiB responses,
small responses and HEAD requests on the same origin connection. Run that
fixture, managed-smoke.py and the separately instrumented TLS pressure
fixture after linking. Assess the complete workload's memory and latency
before choosing a profile; larger origin buffers can increase memory use.
The canonical worker continues to use 16 KiB origin reads by default.


## Optional TLS 1.3 application write batching

[aws-lc-tls13-write-batch.patch](aws-lc-tls13-write-batch.patch) is an
optional patch for the pinned AWS-LC v5.15.0 source above. It groups at
most four ordinary TLS 1.3 application records in the existing ciphertext
write buffer before writing to the socket BIO. Each record retains the
configured fragment limit, authentication tag and sequence number. It does
not change cryptographic algorithms. Early data, older TLS versions and
`SSL_MODE_ENABLE_PARTIAL_WRITE` keep the original application-write path.
A blocked write keeps its original pending data and retry requirements.

Apply it in a separate source tree, along with the optional Linux socket
BIO patch when reproducing that profile, before building and relinking:

~~~sh
patch -d "$AWS_LC_SRC" -p1 < aws-lc-tls13-write-batch.patch
patch -d "$AWS_LC_SRC" -p1 < aws-lc-bulk-retry-test.patch
cmake --build "$AWS_LC_BUILD" --target ssl crypto ssl_test --parallel 4
"$AWS_LC_BUILD/ssl/ssl_test" --gtest_filter='*BulkWriteBackpressureRetry*'
"$AWS_LC_BUILD/ssl/ssl_test"
~~~

The added regression writes 64 KiB through bounded BIO transports. It
checks a real WANT_WRITE, an unchanged pending retry, rejection of a
shorter retry, moving the input buffer when allowed, and byte-exact draining
without duplicated records. The parameter matrix exercises 36 TLS cases;
the 12 DTLS cases return without exercising this TLS-only path. The full
qualified suite ran 2,802 cases: 2,753 passed, 49 skipped, zero failed, with
one additional disabled case. These library checks do not establish
application throughput or latency superiority.

Rebuild the native worker with matching headers and libraries, retain the
upstream LICENSE and NOTICE, then run the application's real slow-reader,
large-response, keep-alive and certificate-reload regressions. Compare
small and large responses, remote-client RTTs, complete process groups and
kernel-recorded peak memory before selecting a deployment profile. This
patch does not enable a worker or change the default image.
