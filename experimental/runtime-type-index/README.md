# Precomputed runtime type index experiment

**Not selected.** Both the index alone and its combination with cached static interface hashes pass the checks below, but neither demonstrates a stable reduction in Caddy RSS. No default build, runtime setting or production configuration uses this experiment. No VPN/HTTP speedup is claimed.

Go 1.27.2 reflection lazily builds a sorted type-pointer slice by walking type descriptors. Earlier traces identified two initialization callers, gob and protobuf; removing one did not avoid the other. This experiment moves the offset enumeration into the linker. A read-only uint32 table retains the existing descriptor order and addresses; runtime constructs its pointer slice from that table. Every offset is checked for range and monotonicity. The original descriptor walk remains the fallback when the optional table is absent.

The paired runtime/linker change appends a slice to private `moduledata`; its previous prefix is retained. On the pinned Linux/amd64 layout, moduledata grows from 568 to 592 bytes; the new slice is at offset 568. The custom linker emits the table only for Linux/amd64 internal executable links with that exact layout. Other links retain a nil tail and the original walk. This is a private Go runtime/metadata format change, not an unmodified official toolchain. Plugin, external-link and broader platform compatibility are not qualified; the fallback alone is not proof of all those cases.

The existing experimental text-layout linker is retained. No Caddy module or function is removed. No GC knobs, forced collection, page eviction or hand-configured production tuning are used. R79 adds only the index; R80 combines it with the separately preserved static-itab cached-hash patch. Neither includes the gob experiment, request-log snapshot or PGO.

## Reproduce the source overlays

`python prepare.py SDK OUTPUT` prepares index-only runtime/test/linker overlays. `--cached-itab` adds the combined research variant and its interface-table fixtures. The SDK source hashes must match pinned Go 1.27.2, output must not exist, and SDK files are never edited. Build the custom linker using `linker-overlay.json`, then use `runtime-overlay.json` and the existing `../startup-layout/toolexec.py` wrapper to build Caddy. `test-overlay.json` additionally includes isolated fixtures. These are research build options, not required user settings or recommended production variants.

The zero-context patches derive from Go runtime/linker source. Applying them retains the original file headers. Go's BSD license is in `GO_LICENSE`; the linker's additional historical copyright and permission notice is retained in `LINKER_LICENSE_NOTICE`. Existing text-layout and cached-itab sources retain their own attribution.

## Correctness and complete binaries

Index-only and combined variants each passed the full short runtime and reflect suites. In each variant, the fixture compared all 3,445 runtime-test type pointers with an independent descriptor walk, both with the table enabled and with the original linker providing the nil-table fallback. The combined variant also verified 467 static compiler hashes and isolated dynamic/static/zero-hash, collision, duplicate-insertion and lookup cases on both paths. Existing text-layout linker unit tests passed. The first harness attempt failed on GOFLAGS quoting before the fallback fixture ran; that failure is preserved and the later attempt uses corrected whole-flag quoting.

Both complete non-PGO Caddy binaries built with unchanged Caddy sources. Independent ELF analysis verified all 16,537 index entries against descriptor walks, sorted names, the read-only 66,148-byte table, and all 3,426 static interface hashes. The original type/itab moduledata field offsets were verified. The table is actual binary data, not an offline model substituted for a built implementation.

| Variant | Complete ELF SHA-256 | Bytes |
|---|---|---:|
| R79 index only | `29dc9a41a4e91153a3785f45cedc549fd582c39c35e90464bc7d53bd989fbb57` | 46,432,416 |
| R80 index + cached static itab hashes | `b85903c7026d4b4bba2a5fca9eafc362fcc91c80fd5676b90f673d7e5c6b6a46` | 46,432,416 |

The custom linker SHA-256 is `61a33bafbc7d78590e1f13f791ddb1c4999b6a0726a66a5daabbfc8d8313374e`. Selected R80 compatibility checks completed: nine Caddy/L4/runtime packages, three HTTP/reverse-proxy/logging packages with the race detector, and the indexed runtime race fixture including its nested race build passed. The race fixture checked 3,573 type entries and 468 static compiler hashes. This does not qualify all platforms, plugin modes or performance; neither experiment is selected.

## Dedicated-host residency measurements, 2026-10-13

Each variant has six component runs in three rotated baseline/candidate pairs. Both use the same ordinary synthetic HTTP/admin/L4 configuration, one CPU, 512 MiB, no swap, UID 10001, dropped capabilities, no-new-privileges and default Go settings. The actual candidate executable is bound read-only over `/caddy` in unchanged baseline image `880c450fc98ce14ecef1ad792faec453914c81a52d89e3dd1b1ccdf7bac172cb`; actual process ELF hashes are verified. No complete candidate image is assembled.

Each run waits one second before its startup snapshot, verifies the HTTP response and admin configuration, then waits one second before another snapshot. Xray, supervisor and VPN load are absent. All containers are stopped and removed. These are component idle/startup memory measurements, not full VPN memory, CPU, throughput, capacity or latency benchmarks. ELF section boundary pages may overlap and residency does not identify executed code. Each cohort is paired internally; values from separate cohorts are not combined into a fabricated performance gain.

| Variant | Pair | Stage | RSS delta, bytes | RSS delta | `.go.type` resident delta, bytes |
|---|---|---|---:|---:|---:|
| r79 | 1 | startup-idle | -499712 | -1.494% | -131072 |
| r79 | 1 | after-probes | -581632 | -1.701% | -131072 |
| r79 | 2 | startup-idle | 831488 | +2.553% | -131072 |
| r79 | 2 | after-probes | 929792 | +2.790% | -131072 |
| r79 | 3 | startup-idle | -114688 | -0.342% | -131072 |
| r79 | 3 | after-probes | 73728 | +0.216% | -131072 |
| r80 | 1 | startup-idle | -73728 | -0.218% | -131072 |
| r80 | 1 | after-probes | 32768 | +0.095% | -131072 |
| r80 | 2 | startup-idle | 311296 | +0.934% | -131072 |
| r80 | 2 | after-probes | 286720 | +0.840% | -131072 |
| r80 | 3 | startup-idle | -294912 | -0.881% | -131072 |
| r80 | 3 | after-probes | 122880 | +0.361% | -131072 |

Both variants reduce resident type-section pages by only 131,072 bytes. Total RSS moves in both directions. R80 uses more RSS after the HTTP/admin probes in all three pairs. The combination therefore does not resolve the whole-product memory constraint. Avoiding these two metadata reads does not establish that the remaining type pages will become nonresident; other startup reads and mapping behavior remain relevant. Neither variant is selected for a default image or further performance claims from this evidence.

## Preserved private evidence

| Evidence | SHA-256 |
|---|---|
| R79 runtime/linker qualification and initial harness failure | `0f8a1b3aa61c623207a042eb10b15c7a9babe167a2301509f0801807696f83aa` |
| R79 complete build metadata + R80 combined runtime qualification | `4cbb609f9e6f261117fcdded993f200049b1a3ab30d0906a813828b0b0e7c2bc` |
| R80 complete build metadata | `0f8c44d9cb75401d28011d96e99463b4bed72f2aeb9f7e35fd548e831769a03f` |
| R79 six-run residency evidence | `72eb69ecf16225c390b3dfaae9220d1a44c50c0c70a08b1aacdd268f64900d70` |
| R80 six-run residency evidence | `8297958fcda06848ae8b6adfa074cac8f6b66d36dc1d6e6ac252ec1a2d1510c0` |
| R80 selected Caddy/runtime race compatibility evidence | `59b0d0331cbbc053f2c1e52c014ed1d3e8d915dd8bcf2433eb1c3408f6c6f05b` |

Raw artifacts and independent audits remain in the private lab. No credentials or infrastructure configuration are included here. The performance objective remains open. This result deprioritizes further type-index micro-optimizations: the remaining work must address the actual ordinary VPN/HTTP process and data-path costs while preserving behavior, rather than assume that metadata field-read models imply whole-product savings.
