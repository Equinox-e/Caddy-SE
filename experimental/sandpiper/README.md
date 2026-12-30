# Building Sandpiper · fe11d09d

[Linux amd64-v1 archive](https://github.com/Equinox-e/Caddy-SE/releases/tag/sandpiper-fe11d09d) · [Measured workload](../../results/sandpiper) · [Local replay](../../benchmarks/sandpiper) · [Hashes](build.json)

The eight characters identify the **executable**. The unchanged HTTP/2 engine and stock Xray use the same versions as the portable Siskin build. The new Layer 4 matcher can dispatch static SNI rules with literal ALPN lists, including an ACME route ahead of a second route for the same hostname. The fast path checks routes in the configured order. It hands unfamiliar, incomplete or fragmented input back to the full matcher with the original buffer and deadline. It also honors a terminal close on a miss.

## Source and build

* Review [the exact delta](route.patch) between the [prior](prior) and [changed](changed) Go overlay files. These sources carry an extra `.txt` suffix so ordinary Go builds skip them. Apply the patch to materialized overlay sources with that suffix removed. [patch31.py](patch31.py) performs the transformation during a build.
* [The engine](../siskin/snapshot/rust) and [Siskin toolchain](../siskin/kit) supply the remaining sources and transformations. The historical Dockerfiles build a different target.
* [build31.py](build31.py) checks the source commit, Go toolchain, earlier executable, Rust archive and linker inputs. A clean checkout of the tag alone lacks generated intermediates. Rebuilding requires the pinned Siskin setup, including the custom linker. The build host used Go 1.27.2 and Rust 1.85.1. Toolchain paths and target flags can change output bytes.

Follow [the Siskin steps](../siskin#build-sequence) in separate scratch directories. Keep the clean worktree at `ce16cbc069a9f5769a71b2b97122c38f142c6ae7`. Retain the completed Siskin build, generated Go overlay, static archive, linker and assets. Use a disposable copy of the kit with the same layout as the builder. The v1 recipe removes the Rust v2-only CPU requirement, uses the baseline compiler target and checks the resulting library against the recorded digest. Use a fresh Linux build directory with the prepared spool and registry. The original build scripts also include a Windows Zig adapter.

```sh
# KIT is the writable kit with generated intermediates, SRC the clean base.
# SE points to this directory. V1_BUILD holds fresh Linux build inputs.
python3 "$SE/prepare_v1.py" "$KIT"
(cd "$V1_BUILD" && python3 "$KIT/rust-v1.py" siskin)
# Transfer the verified siskinlegacy.a into KIT if using separate builders.
python3 "$SE/build31.py" "$KIT" "$SRC"
sha256sum "$KIT/sandpiper/caddy-se"
```

The measured archive SHA-256 is `1e011073d926df80d6bbc34ac5422c4de680b3416b7fb6d0995428470fbfb15c`. The **executable** SHA-256 is `fe11d09dab99a97e349124fd7804e988a01dd5d5f274844ee78196557e94d23c`. Stop on any failed input check. To inspect the release, verify `SHA256SUMS`, extract the archive and run `./caddy-se version` and `./caddy-se list-modules`. Validate your own JSON as the service user before changing any listeners.

## Unix sockets and availability

The [one-CPU test profile](test-profile.env) applies only to the SE front end. The measured SE scheduler was Linux SCHED_BATCH. A single executable handles TLS, Layer 4 and the HTTP/2 proxy. Switching transport is a coordinated change at both ends. The L4 dial addresses in the [example generator](../../benchmarks/sandpiper/configs-16.py.txt) are `unix//tmp/l4/vision.sock` and `unix//tmp/l4/trojan.sock` inside a private lab. Xray listens on matching file paths, omits the TCP port and accepts PROXY v2. Both processes need the same directory view. The internal HTTP/2 and fallback listeners remain on loopback TCP.

For real services use a dedicated directory writable only by the listener owner, with traversal and socket write access for the proxy. Use separate private paths for each instance. Configure the service supervisor to serialize stop, cleanup and start. Run [socket_prestart.py](qa/socket_prestart.py) as the listener owner **after both listeners stop**, before opening their private sockets. It retains lock files and only removes a service-owned socket after a refused connection and a successful identity recheck. An ambiguous file, a changed inode, an active listener or a held lock stops cleanup. Never use a wildcard deletion rule. Run `python3 qa/guardtest34.py` on Linux to test refusal paths.

The hook is separate from the Caddy executable. A managed Xray installation needs its own supervisor integration and a reliable source of current users. Keep the previous TCP listeners and their configuration recoverable. Verify both routes and live membership after a change. The lab confirmed that new connections recover after Xray restarts. An Xray crash terminates sessions it owned.

[Matcher tests](changed/modules/l4tls/gate31_test.go.txt) use the Siskin package fixtures. [Linux test log](qa/tls-test.txt) · [Third-party notices](../../THIRD_PARTY.md) · [Rust licenses](../xhttp/licenses) · [AWS-LC notices](../siskin/licenses).
