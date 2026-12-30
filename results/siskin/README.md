# Siskin with stock Xray

[All paired measurements](pairs.md) · [p99 by protocol](protocols.md) · [CSV](results.csv) · [Startup readings](baseline.csv) · [Diagnostics](diagnostics.md) · [Release assets](https://github.com/Equinox-e/Caddy-SE/releases/tag/siskin-ca6ea2af)

![Per-pair savings](savings.svg)

Download the results ZIP from the release and open `comparison.html` locally for the interactive Russian-language chart. The tables here also render directly on GitHub.

## What ran

Each simultaneous pair used CPU 5 and CPU 6. The second pass swapped them. Each side ran its own proxy and unmodified Xray 26.7.28 on **one logical CPU**. The client Xray, workload generator and echo service ran outside the measured group. Both sides used 96 connections per protocol, ten exchanges per connection, 80 exchanges per second and roughly 48 seconds per pass. The size is the number of uncompressed application bytes in each direction. All 3,840 exchanges had to pass integrity checks.

| Workload | XHTTP mode | Verified payload per side | Useful throughput |
|---|---|---:|---:|
| 128 KiB | stream-one | 960 MiB | ~167.8 Mbit/s |
| 16 KiB | packet-up | 120 MiB | ~20.98 Mbit/s |

```mermaid
flowchart LR
  A[Client Xray] --> B{SNI routing}
  B -->|Vision or Trojan| C[Unix sockets]
  C --> X[Stock server Xray]
  B -->|gRPC or XHTTP| D[TLS and HTTP/2]
  D -->|local TCP| X
  X --> E[Echo service]
```

SE handles SNI, L4 relay, TLS and HTTP/2 in one process. Both references forward the HTTP/2 branch to a local TLS listener. The reference Caddy is a conventional build with L4 and PROXY protocol support. The nginx configuration uses PROXY protocol. This compares deployed routing designs, including their different numbers of loopback connections. The two sizes also change XHTTP mode.

SE runs with SCHED_BATCH, GOGC 32, the large window preset and ingress optimizations. Both server Xray processes use GOMAXPROCS 1 and GOGC 60. The ordinary gRPC setting preserves message boundaries. The additional Tun 3 trial changes framing in a dedicated stream experiment and passed only six of eight nginx comparisons. It stays off in the main comparison.

## Interpretation

CPU is cumulative server-group CPU time. Peak memory is the combined cgroup v2 `memory.peak` over the load window. p99 is measured across complete exchanges, including both directions. Each row must satisfy all four tests before rounding. Verified byte counts must be equal, throughput must differ by less than 0.5%, CPU time and peak memory must each fall by at least 20%, and aggregate p99 must be at most the reference p99.

* The main series contains four pairs against each reference. The portable runner repeated the four nginx pairs. No failed optional runs were merged into the standard ranges. Eight pairs on one machine do not establish a universal performance guarantee.
* The maximum throughput difference in the standard rows was 0.00389% against nginx and 0.09375% against Caddy. Review [the table](pairs.md) for absolute CPU seconds, MiB and milliseconds.
* Against nginx, the maximum sampled sum of process PSS fell by 10.37–17.79%. Before TLS the group used a median 11.012 MiB versus 9.883 MiB on nginx. In the Caddy series the medians were 10.924 versus 18.127 MiB.
* In the repeat, Trojan p99 increased by up to 11.2% and gRPC p99 by up to 0.7% in one pair. This is visible in the [protocol table](protocols.md). The aggregate p99 fell in all standard pairs.
* [Source layout](../../experimental/siskin) and [benchmark harness](../../benchmarks/siskin) are pinned to this release. `ca6ea2af` is the prefix of the SHA-256 of the executable.

## Repeat the benchmark

Use a dedicated Linux amd64 x86-64-v2 test host. The scripts need CPUs 0 through 8 available, at least 4 GiB of spare memory, cgroup v2 with resettable memory.peak, systemd transient units, Docker on the systemd driver, iproute2, util-linux, Python 3.11+ under /usr/bin, curl with HTTP/2, OpenSSL and Go. The published probes used Go 1.27.2. The runner needs root for isolated namespaces and cgroups. Review the [runner and additional requirements](../../benchmarks/siskin) before using it. It generates test certificates and synthetic clients.

1. From the [release](https://github.com/Equinox-e/Caddy-SE/releases/tag/siskin-ca6ea2af), put the Linux archive, benchmark-routing.zip and SHA256SUMS in a fresh directory. Supply the official Xray binary as `xray`. For the Caddy series also provide a Caddy build with the L4, TLS, PROXY protocol and HTTP modules as `stock`. Use the same binary on both sides where applicable. Fetch the reference image before testing.

```sh
sha256sum --check --ignore-missing SHA256SUMS
tar -xzf caddy-se-ca6ea2af-linux-amd64-v2.tar.gz caddy-se
echo 'ca6ea2afde1cbbe09000b8bfbe38850b74a43e197561e01dfc49b352af040031  caddy-se' | sha256sum -c -
unzip benchmark-routing.zip -d bench
cd bench
sha256sum -c SHA256SUMS
python3 -I run.py --profile wide-stream --reference nginx --window large --ingress --scheduler process
CGO_ENABLED=0 go build -trimpath -o tls-check check.go
CGO_ENABLED=0 go build -trimpath -o tls-probe probe.go
sudo install -d -o root -g root -m 0755 ./bin
sudo install -o root -g root -m 0755 ../caddy-se ./bin/candidate
sudo install -o root -g root -m 0755 ../xray ./bin/xray
sudo install -o root -g root -m 0755 tls-check ./bin/check
sudo install -o root -g root -m 0755 tls-probe ./bin/probe
sudo docker pull nginx@sha256:5cb45c65713151f856f6b64f6a9b6a96b74d6a10709a7aa18919a444fd00bffa
```

2. One invocation runs both CPU assignments. Save each run to a fresh output directory. The reference Xray SHA-256 was `64d46afb80adea1bf97a0d467e83f4a9ac1ebd0995891e84bca3f1a1d1affb1d`. The reference Caddy hash was `b1f760c0e8aa85ad14206b5ce36df2b1a2f59339debba8d5bf5ca5a2b4456d1d`. Record your own binaries' hashes when comparing different versions.

```sh
set -eu
out=$(mktemp -d)
run_pair() {
  file="$out/$1-$2.json"
  sudo /usr/bin/python3 -I run.py --profile "$1" --reference "$2" --window large --ingress --scheduler process --run > "$file"
  python3 -I assess.py "$file"
}
run_pair wide-stream nginx
run_pair wide-packet nginx
# Run these three lines for the Caddy comparison.
sudo install -o root -g root -m 0755 ../stock ./bin/stock
run_pair wide-stream caddy
run_pair wide-packet caddy
```

The runner validates the binary inputs and the fixture. The checker recomputes the target from your JSON. To verify the published report without starting a service, run `python3 -I verify.py` from the directory containing this page and results.csv. It checks all 24 row decisions, including the optional mode, and rebuilds the two tables and SVG in memory.
