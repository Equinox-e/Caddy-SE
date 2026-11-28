# Runtime interface hash experiment

**Not selected.** The runtime patch passes the checks below but does not reduce resident type metadata in the measured Caddy configuration. It is not part of the default build and has no demonstrated VPN or HTTP performance benefit.

Go 1.27.2 static interface tables already contain the concrete type hash written by the compiler. This experiment uses that cached value when inserting an interface table into the runtime hash table, retaining the original type-descriptor lookup for zero hashes and dynamically created tables. Lookup, collision probing, ABI, table layout, modules, and reflection remain unchanged. No GC/environment tuning, page eviction, or forced collection is used.

`iface.patch` derives from Go runtime code; its original copyright and BSD license apply (`GO_LICENSE`). The two fixture files are new isolated tests. `prepare.py SDK OUTPUT [--test-fixtures]` creates a source-hash-gated overlay for the pinned SDK without editing it. Use `go test -overlay OUTPUT/overlay.json -short runtime reflect` for runtime checks with fixtures; build Caddy using an overlay without fixtures. This is an experimental runtime modification, not an unmodified official Go runtime.

## Correctness and binary checks

Baseline and patched runtime fixtures each verified 467 compiler-produced static hashes, plus isolated static/dynamic/zero-hash, collision, duplicate-insertion and lookup cases. Full short runtime and reflect tests passed. The complete non-PGO Caddy binary built with unchanged Caddy source, dependency inventory and build flags; all 3,426 static Caddy interface hashes independently matched the concrete type hashes. Nine selected Caddy package suites and three selected race suites passed. These checks do not establish every platform or runtime integration as supported.

Candidate ELF SHA-256: `b3d7e025de09abe0b87233a472c0e71bb955a9a7964e147027c4334569477680`; 46,366,880 bytes. Baseline ELF: `6208689de7a31c49d2a312e5d20fb37c64e71a4dafbb32361f1c072ccefb1a52`. Both use the existing experimental code-layout linker. No complete candidate image was assembled: the diagnostic binds the candidate executable read-only over `/caddy` in the unchanged baseline image `880c450fc98ce14ecef1ad792faec453914c81a52d89e3dd1b1ccdf7bac172cb` and verifies the actual process executable hash.

## Residency diagnostic, 2026-10-13

Six component-only runs in three rotated pairs on the dedicated test host: one CPU, 512 MiB memory, no swap, UID 10001, dropped capabilities, no-new-privileges, default Go settings. The same ordinary synthetic HTTP/admin/L4 configuration was used. Each run waits one second, samples RSS and ELF page residency, verifies the HTTP response and admin configuration, then waits one second and samples again. Xray, supervisor and VPN traffic are absent. All containers were stopped and removed. This measures idle/startup component memory, not loaded VPN memory, traffic capacity, CPU or tail latency. Resident pages do not identify executed code; ELF section boundary pages may overlap.

| Pair | Stage | Candidate RSS delta, bytes | RSS delta | `.go.type` resident delta, bytes |
|---|---|---:|---:|---:|
| 1 | startup-idle | -442368 | -1.309% | 0 |
| 1 | after-probes | -344064 | -0.997% | 0 |
| 2 | startup-idle | 434176 | +1.342% | 0 |
| 2 | after-probes | 360448 | +1.089% | 0 |
| 3 | startup-idle | 163840 | +0.491% | 0 |
| 3 | after-probes | 176128 | +0.516% | 0 |

The type section had 4,845,568 resident bytes in every sample. Total RSS moved in both directions by roughly 1%; two of three candidate pairs used more memory. Cached hashes therefore did not solve the observed metadata residency cost. The hypothesized benefit is unconfirmed; no throughput benchmark or default activation is justified from this diagnostic. Further work must locate the reads that keep the type section resident before pursuing a larger metadata/layout change.

## Preserved evidence

The private lab retains full raw artifacts and independent audits, without including host credentials or infrastructure configuration here:

| Evidence | SHA-256 |
|---|---|
| Runtime tests and complete binary build metadata | `7073b16387327a1372269e05a3ac4e7d37b1b18be0f1ba0c4cbe08607fb5712d` |
| Caddy normal and race compatibility tests | `ec915d8db1feb790522b3e5086ccbc71664d2f0fe17ef4abdb94f27b0111d315` |
| Six-run residency raw evidence | `85811c2e22a9442fcdda44bc3107727962a2105444a7e8ab8b122700255b919d` |

The overall VPN/HTTP performance objective remains open. This experiment is a rejected memory hypothesis, not a claimed optimization.
