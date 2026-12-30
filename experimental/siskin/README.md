# Building Siskin

Linux amd64, x86-64-v2. This is the unified Caddy, Layer 4 and HTTP/2 build tested in the [mixed VPN benchmark](../../results/siskin). The eight hex characters identify the **executable**. The Git base is [ce16cbc](https://github.com/Equinox-e/Caddy-SE/commit/ce16cbc069a9f5769a71b2b97122c38f142c6ae7).

## Source map

* [Caddy](../../caddy-core) and [Caddy L4](../../caddy-l4) contain the base changes. The executable uses additional Go overlays and a Rust static library. The repository's default Dockerfile belongs to the older HTTP build.
* [Go overlay excerpts](snapshot/go) and [the embedded HTTP/2 engine](snapshot/rust/src) are the materialized sources for inspection. The Go files here use a text suffix to keep them out of unrelated Go packages. The snapshots include source from different packages. The build kit places the files under their intended paths.
* [Build kit](kit) contains the source transformations, tests, lockfiles, checksums, linker changes, symbol profiles and version-specific build instructions. [Siskin Rust changes](kit/siskin_rust.py), [TLS buffer](snapshot/rust/se_io.rs), [command startup](kit/se_siskin_cmd.go), [Go build](kit/build-siskin.py).
* [Third-party notices](../../THIRD_PARTY.md), [Rust licenses](../xhttp/licenses) and [additional AWS-LC notices](licenses) accompany the distribution.

## Build sequence

Use a clean detached worktree for the exact base. Run these commands from the repository root. Keep the kit and scratch space outside that worktree.

```sh
set -eu
export KIT="$PWD/experimental/siskin/kit"
export SRC="$(mktemp -d)/source"
git worktree add --detach "$SRC" ce16cbc069a9f5769a71b2b97122c38f142c6ae7
(cd "$KIT" && sha256sum -c SHA256SUMS)
```

This is a research build with a custom Go 1.27.2 linker and generated overlays. It also uses Rust 1.85.1, the Linux GNU target and a pinned TLS implementation. Exact paths, static libraries, external linking and compiler versions can affect output bytes. The kit includes a Windows cross-linking adapter for Zig 0.14.1. It is not a one-command Linux rebuild.

1. Follow [the base instructions](kit/BASE.md) and [dispatch setup](kit/DISPATCH.md). Retain the intermediate outputs for [admission](kit/ADMISSION.md) and [flow](kit/FLOW.md).
2. Follow the [build notes](kit/README.md) in dependency order through the Tern engine and Finch layout steps. Use [rust-siskin.py](kit/rust-siskin.py) with the `siskin` target in the Siskin step. Compare the library digest to [siskin.sha256](kit/siskin.sha256).
3. Complete the [Siskin section](kit/README.md#сборка-siskin) with the same build name and run the test binaries in an isolated Linux test environment.

To test a downloaded release on a compatible CPU, extract the archive and check the executable before validating a copy of the proposed configuration.

```sh
echo 'ca6ea2afde1cbbe09000b8bfbe38850b74a43e197561e01dfc49b352af040031  caddy-se' | sha256sum -c -
./caddy-se list-modules
./caddy-se validate --config ./Caddyfile --adapter caddyfile
```

Configuration support differs across builds. The native HTTP front end requires explicit routes. Ordinary Caddy handlers remain available for other routes when the corresponding modules are compiled in. Keep experimental stream coalescing disabled for arbitrary gRPC services.
