# Gob pointer-method check experiment

**Not selected:** correctness checks pass, but the Caddy residency diagnostic shows no reduction in resident type metadata and mixed RSS. This overlay is excluded from the default build; it has no demonstrated VPN or HTTP performance benefit.

The Go 1.27.2 `encoding/gob` method check constructs a pointer type even when that pointer cannot introduce any methods. This patch skips that final pointer check for predeclared and unnamed non-struct types. Defined types keep their original checks. Unnamed structs also keep the check because embedded fields can promote pointer methods. The preceding value/interface and indirection checks are unchanged. This follows the [Go method-set rules](https://go.dev/ref/spec#Method_sets) and [receiver restrictions](https://go.dev/ref/spec#Method_declarations). Gob registration, encoding/decoding algorithms and wire format are unchanged by the patch.

The patch and reference function in the fixture derive from Go's `encoding/gob/type.go`: Copyright 2009 The Go Authors. All rights reserved. Go's BSD license is retained in `GO_LICENSE`. The additional fixture cases compare the modified function with the original across predeclared and unnamed types, defined scalar/slice types, value/pointer methods, embedded fields, multiple indirections, interfaces and dynamically constructed structs, against six marshaling interfaces.

`python prepare.py SDK OUTPUT [--test-fixtures]` creates a source-hash-gated overlay without editing the SDK. With fixtures, use `go test -overlay OUTPUT/overlay.json -short encoding/gob reflect`. Race checking uses the same overlay. This is a modified standard library, not an unmodified official Go build. No runtime GC or environment tuning is required.

## Checks and binary

Baseline and prototype differential fixtures passed. Complete short gob and reflect tests passed. The full short gob race suite passed on the dedicated host, including large-slice/map tests and examples (98 top-level passes). Three earlier attempts on the smaller build host hit the 256 MiB available-memory guard and are preserved as failed attempts, not passes. Limiting compiler concurrency did not fix this: the test executable itself used over 1.4 GiB. Running parallel test cases sequentially still exceeded that host's guard; the unchanged test binary was moved to the larger host and completed with `-test.parallel=1`. No tests were excluded by the driver and no GC/race environment knobs were changed. The test framework parallel limit is not a Caddy runtime setting.

The complete non-PGO Caddy ELF is `1271496514625190a70e4f245875f09375406c68932e4aacd451d0cd0b04b5e6`, 46,366,880 bytes. It uses only this gob overlay, unchanged Caddy source, the previous code-layout linker and identical dependency inventory/build flags. It includes no experimental runtime hash patch or tracer. Nine selected Caddy package suites and three selected Caddy race suites also passed. Their frozen logs, drivers and resource guards were independently audited; these checks do not establish every platform as supported.

## Component residency diagnostic, 2026-10-13

Six runs in three rotated baseline/candidate pairs on the dedicated host use the same ordinary synthetic HTTP/admin/L4 configuration. One CPU, 512 MiB, no swap, UID 10001, dropped capabilities, no-new-privileges and default Go settings. Candidate ELF is bound read-only over `/caddy` in the unchanged baseline image `880c450fc98ce14ecef1ad792faec453914c81a52d89e3dd1b1ccdf7bac172cb`; actual process ELF hashes are verified. No complete candidate image was assembled.

Each run waits one second before a startup snapshot, verifies the HTTP response and admin configuration, then waits one second before another snapshot. No Xray, supervisor, VPN traffic, forced GC or page eviction is present. All containers are stopped and removed. This is idle/startup frontend memory evidence, not loaded VPN memory, CPU, capacity or tail-latency evidence. ELF section boundary pages may overlap; residency does not identify executed code.

| Pair | Stage | Candidate RSS delta, bytes | RSS delta | `.go.type` resident delta, bytes |
|---|---|---:|---:|---:|
| 1 | startup-idle | -184320 | -0.550% | 0 |
| 1 | after-probes | -98304 | -0.287% | 0 |
| 2 | startup-idle | 94208 | +0.282% | 0 |
| 2 | after-probes | 57344 | +0.168% | 0 |
| 3 | startup-idle | 446464 | +1.343% | 0 |
| 3 | after-probes | 380928 | +1.118% | 0 |

The type section remains 4,845,568 resident bytes in every sample. Two of three candidate pairs use more RSS. No stable memory saving is demonstrated and no traffic improvement follows from these measurements.

## What the diagnostic traces establish

A separate instrumented runtime binary reports that the original first descriptor walk, already triggered by `caddy version`, comes from gob's pointer-method check. With this gob patch, the first walk instead comes from `google.golang.org/protobuf/internal/impl.fieldInfoForList`, through `reflect.PointerTo`, during protobuf descriptor initialization. Both walks enumerate 16,537 descriptors. This identifies at least two callers; it does not prove they are the only causes of residency. Instrumented binaries are not used for performance claims. Further work should examine the shared type-index construction rather than assuming one initialization call accounts for the whole cost.

## Private evidence identifiers

| Evidence | SHA-256 |
|---|---|
| Original runtime caller trace | `659394ebe264cf40b499d34c70d1982297911303eb4d99a042c594221698c395` |
| Three guarded attempts, normal checks and race binary compilation | `a4d6f95dc490523366609e7074a8e13e01ed52f999db1e9af66e90d0cc04c63a` |
| Completed dedicated-host race suite | `e050f5aa6522cbca5013ece7049549c8efd9daca025f1e35e9ea29493967030d` |
| Complete candidate binary build metadata | `4621d9031e23b6d222ac64baa2cecff994cb790fbac3485a3785bffca08861c1` |
| Caddy normal/race compatibility | `392cd55de96a658f4d88fffe044b658f390af95ef9d1fcba171828d1626a358a` |
| Second runtime caller trace, with gob shortcut | `7b04ef2f1e4b8c84c0e69ffefbe8ea151dd845f6766ca7682b6ccfeb4baa0760` |
| Six-run residency raw evidence | `7a6092c86f12113363d148362838e30437fd237f8719f0eb6b4b13362fb1b435` |

The private lab preserves raw results and independent audits. No credentials or infrastructure configuration are included here. The overall VPN/HTTP performance objective remains open.
