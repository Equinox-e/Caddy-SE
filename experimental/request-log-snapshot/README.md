# Immutable request-log snapshot experiment

This experiment reduces work in the actual Caddy HTTP request path before middleware executes. It is an explicit Go overlay, outside the default build. It does not remove the original request snapshot or change user configuration.

Request serialization adapts Caddy's `modules/caddyhttp/marshalers.go` and internal header marshaler, copyright 2015 Matthew Holt and The Caddy Authors, under [Apache License 2.0](../../caddy-core/LICENSE). That attribution and license apply to the derived experimental Go implementation.

The snapshot copies only fields consumed by structured request logging. Header names and values are preserved in private flat storage, including nil and empty value lists; middleware may mutate or replace the original map and backing slices. Transfer encodings are copied separately within the same storage. Context values remain deferred and the original TLS state pointer remains shared, matching the existing `http.Request.Clone(r.Context())` logging behavior. Credential redaction and array types used by built-in logging filters are preserved. The public `LoggableHTTPRequest` type and marshaler remain unchanged.

The internal server log field uses a different concrete object marshaler. External custom zap cores that type-assert that internal object require additional compatibility validation. This experiment does not claim exhaustive third-party logging compatibility.

## Qualification

Actual-module normal and race tests passed for `caddyhttp`, `reverseproxy` and `logging`. Differential fixtures compare the original clone with the compact snapshot before and after header/value/map/URL/method/host/URI changes, credential policy, IPv4/IPv6/non-address peers, nil/empty transfer encodings and headers, late context-variable changes and original/replaced TLS pointers. Actual access/error pipelines and concurrent mutations of original headers are exercised. An initial race setup failure due to missing libc development headers is retained; the independent retry passed after adding development packages without upgrading runtime packages.

For one three-header fixture, all three allocation repetitions measured 928 B / 6 allocations for the original clone and 336 B / 3 allocations for the compact snapshot. These are construction-only microbenchmarks, not exact savings per complete request, resident-memory reductions or server speedups. Timings from the shared build host are not performance evidence. Compatibility checks reused the previous compiler training profile and linker; the new performance binary is built without PGO to isolate this source change.

Full private evidence archive SHA256: `e90771551fccbf7aea922693ee5873b2d3dffd4fae49f5bf08219d780dba1dc9`. Frozen source/driver/tool hashes, baseline-source equality, all resource guards, package logs and the preserved failed setup were independently checked. Full-core race/lint/cross-platform qualification and whole-image HTTP/VPN performance remain open. No default promotion, publication or deployment.

The full binary subsequently built without PGO. Module inventory, dependency versions and build flags are identical to the previous startup-layout control. Nine normal package checks without PGO passed: HTTP, reverse proxy, logging, templates, file server, layer4, l4proxy, l4tls and VPN runtime. The allocation fixture repeated the same 928/336 B and 6/3 allocation results without PGO. Separate private build and normal-check archives have SHA256 `acc8e295e1df07d505ec35523b49058b64e369c7c25cc622b989a9cdc97d3a64` and `160c4a11eb7b77be07ea94941d24cca789d83b2fa7d659781319393d84815b06`.

Experimental image `sha256:80ce329ae80b6928c735881d0e031a32670ef551f464b7aa7eba681369ea72a0` contains Caddy executable `bfdbbfe6f776343468714b6f2affe5b8d1ad8e110e8a0d5f2c30f9a60e3c54a1` (46,375,072 bytes). Independent OCI/config/base-layer and rootfs checks verify that only `/caddy` differs from image `sha256:880c450fc98ce14ecef1ad792faec453914c81a52d89e3dd1b1ccdf7bac172cb`. Full image archive SHA256 is `d58c1e75176104b1cf8dff31950c4beab3764851f893e3106a032faabb5a2536`. This establishes image identity and selected compatibility, not a performance result or default selection.

The completed [R74 HTTP comparison](../../docs/HTTP_REQUEST_LOG_SNAPSHOT_COMPARISON.md) retains 48 measured windows, two calibrations and all three repetitions. The experiment is **not selected for the default build**: relative to the previous image, the combined CPU/RSS/service/scheduled-tail gate passes one of six reverse-proxy pairs and zero of six static-response pairs. Static CPU/request is higher in all six pairs (+0.208% to +4.788%). The allocation reduction did not establish a repeatable whole-component improvement or nginx superiority.

## Reproduce the overlay

Run `python experimental/request-log-snapshot/prepare.py OUTPUT_DIRECTORY` from the repository, then use the emitted `overlay.json` with Go's `-overlay` option against the actual main module and local module replacements. The output must not exist. Baseline and experimental source hashes are checked before writing; the original source is not modified. Use the pinned compiler/linker and an isolated test module manifest where needed. Full-image comparison against the previous Caddy, production and nginx is required before selection.
