# Startup function layout experiment

This isolated Go 1.27.2 linker overlay groups initialization functions, all runtime functions and their direct-call closure before the remaining text. Each partition retains its original relative order. No function, module, asset or runtime feature is removed. Call targets and addresses are resolved by the normal linker after ordering. Compile-unit function lists follow the new global order.

The change applies only to internal Linux/amd64 executable links with DWARF disabled. Other target/mode combinations retain the upstream ordering. This is experimental build tooling, not the default product build, a custom runtime, or a user performance setting. It does not replace stock Xray or change its executable.

## Why investigate layout

Ordinary-profile diagnostics identified a large file-backed frontend RSS gap versus nginx. Residency alone does not prove a function executed or that a page can be removed. Grouping initialization and its direct helpers may reduce the number of neighboring code and metadata pages that become resident, while keeping every function available.

The completed R62 untraced startup diagnostic, with the same Caddy source and module inventory, observed:

| Stage | Reference RSS MB | Layout RSS MB |
| --- | --- | --- |
| Startup idle | 40.444 | 33.280 |
| After verified HTTP/admin probes | 41.009 | 34.120 |

These are one-run frontend-only observations with no VPN traffic, supervisor or Xray, not whole-stack resource qualification. Both instances use the same image; the layout ELF is mounted over `/caddy`. Earlier init-trace diagnostics gave a larger apparent saving; tracing itself touches metadata, so those numbers must not be substituted for this untraced result. Neither diagnostic proves sustained traffic, active HTTP throughput, p99 improvement or nginx superiority. See the [ordinary-profile comparison](../../docs/VPN_ORDINARY_GO_COMPARISON.md) for the still-failing whole-stack memory requirement.

## Prepare and build

`prepare.py` requires the exact archived Go 1.27.2 SDK (SHA256 `aaf36908c6c6e01717832506336e0cec2813b521b2075afcfa8b25be2e5b9e40`). It reads the upstream linker source and produces an isolated overlay, retaining the upstream source and license comments. It refuses an existing output directory and never edits the installed SDK. The generated manifest records original and modified input hashes. `--overlay-root` specifies the output directory as seen inside the build container; it is a build path, not a product runtime option.

```sh
python3 prepare.py --sdk-archive /path/go127-sdk.tar.gz \
  --output /path/overlay --overlay-root /work/overlay
# Within that exact SDK, with /path/overlay mounted at /work/overlay:
go test -p 1 -overlay /work/overlay/overlay.json \
  -run TestBedolagaStartupOrder -count=1 cmd/link/internal/ld
go build -p 1 -trimpath -overlay /work/overlay/overlay.json \
  -o /work/link-r60 cmd/link
```

Build the unchanged experimental Caddy source with the original release flags and `-toolexec 'python3 /path/toolexec.py /path/link-r60'`. The wrapper substitutes only the linker. Its canonical `link version ...` response includes the linker's SHA256 so a different linker cannot reuse the previous link action's cache identity. Compiler calls pass through unchanged.

## Checks and remaining qualification

Five Go ordering cases cover closure, cycles, multiple roots, stable partitions and names that are not initialization roots. Gofmt and those linker tests pass; the custom linker builds. Two Python tests additionally exercise renamed-linker version normalization, content-sensitive cache identity and compiler/linker dispatch. The exact candidate starts, serves the same HTTP bytes and returns the same admin config.

All 52,825 function names, including multiplicity, are preserved. All function-to-next-function spans are identical except `internal/runtime/gc/scan.FilterNilAVX512`: its original bytes are identical and it has an additional 32 bytes of `0xcc` alignment padding. That exception is independently checked, not ignored. ELF size remains 46,366,880 bytes; `.text` grows by 32 bytes. Module inventories match exactly. This inventory audit is not a proof of runtime semantics.

Target Caddy templates, fileserver, VPN-runtime, L4, proxy, TLS and the full upstream Chroma test corpus pass with the custom linker and stripped test binaries, which activate the ordering change. The successful L4 tests run from the actual main module so its local Caddy/L4/Chroma replacements apply; tests from the standalone L4 module would resolve upstream Caddy instead. Full core race/lint, broader toolchain tests, other architectures/modes, active HTTP and full-image repeated VPN/auxiliary comparisons remain open. No default promotion or performance qualification is asserted.

Candidate ELF SHA256 `6208689de7a31c49d2a312e5d20fb37c64e71a4dafbb32361f1c072ccefb1a52`; custom linker `065a98bfb85530e8513ce325c7887b535aa741d98bba93a3fb5f5a6297536199`; reference Caddy `9d632acc44b949dd481c81bb4f258f736adfe9fafe8461eb6f3bded46cd8f5e4`. Private binary archive SHA256 `b2be85072582db8e3da9a91e31f3b96be36e74a113c7f4ffe43d4467a2430f2a` (22,222,064 bytes); untraced R62 archive `416fb147aff19271f0b1e65548d91a5b149a906de4e54d5a80715f386b1d5d9d` (89,973 bytes). Exact archive hashes, frozen drivers, process identities and cleanup are independently checked. Private raw fixtures, SDK archives and executables are not committed.

The first linker test container had a no-exec temporary mount, and the first Caddy build wrapper returned the renamed tool's basename in its version response; both terminal failures are retained before correction. Two later test attempts hit the unchanged disk guard; another exposed an overlong Unix socket path in the test temporary directory. Tests were completed with a short owned temporary path and a bounded temporary build-cache overlay with the original private cache as its lower layer. All temporary mounts were unmounted. Completed old binaries and duplicate archives were offloaded only after verified backups and no-live-FD checks. These changes affect build/test storage only; product CPU/RAM accounting is unchanged.

The independent source audit reproduces the complete generated overlay byte-for-byte from the pinned SDK. The preparer now explicitly emits LF for JSON metadata on Windows as well as Linux; this portability correction does not change the qualified Linux Go inputs. Linker/source archive SHA256 `520f259577b40649ae88031f7bf920323458b8c0955b66f782685ec9251ce518` (22,252,182 bytes), build/test archive `da218ce954ebc1cd03072d7c916f494c1873630e53eb25bfcc2cc2eea1e0c185` (6,025,873 bytes). All failed attempts remain in the evidence.

The experimental complete image `sha256:880c450fc98ce14ecef1ad792faec453914c81a52d89e3dd1b1ccdf7bac172cb` changes only `/caddy` against the previous experimental image. Files, permissions, UID, entrypoint, supervisor and native frontend are preserved. Stock Xray is supplied as the unchanged separate executable. Export archive SHA256 `5278536fb96fa5509d930dbd00228a399c68399a10f077df6499489caf5af245` (51,435,005 bytes); independent verification checks the OCI manifest ID, config and every compressed/uncompressed layer digest. This establishes image identity, not performance acceptance or default promotion.

## External linking with the unified router

The separate `prepare-external.py` experiment applies the same stable ordering to an externally linked Linux amd64 executable with DWARF disabled. The original internal-link preparation above is unchanged. The new script checks the installed Go version and the SHA-256 of the linker source. It creates private build inputs and leaves the installed SDK unchanged. The host builds the linker first. For an SDK installed in a Go module cache, use a temporary GOMODCACHE only for the two standard-library commands below.

```sh
# Run in experimental/startup-layout with the host Go 1.27.2 toolchain.
work=$(mktemp -d)
python3 prepare-external.py "$work/layout"
python3 test_toolexec.py
GOMODCACHE="$work/mod" go test -overlay "$work/layout/overlay.json" -run TestBedolagaStartupOrder -count=1 cmd/link/internal/ld
GOMODCACHE="$work/mod" go build -trimpath -overlay "$work/layout/overlay.json" -o "$work/link-se" cmd/link
# Add this argument to the final unified go build in the same shell.
wrapper="python3 \"$PWD/toolexec.py\" \"$work/link-se\""
# go build -toolexec "$wrapper" -ldflags "-s -w" ...
```

The Windows host wrapper handles link.exe and propagates child exit status synchronously. A Linux amd64 cross-build retained the module inventory and passed the L4 relay and unified TLS tests. Two 36-second gRPC comparisons with stock Xray, 96 slots and 128 KiB each way showed less than 1 MiB lower peak sampled joint PSS. Whole-stack CPU changed by +2.2% and −0.8%. Total p99 changed by +71.7% and −4.3%. These pairs do not establish a stable benefit. The unified build continues to use the standard linker.
