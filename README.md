# Caddy SE

**Sandpiper · fe11d09d** combines Layer 4 routing, TLS and the HTTP/2 reverse proxy in one Linux amd64-v1 executable. This release adds a static SNI and ALPN routing path, keeps ACME ordering intact and includes a Linux helper for safely recovering stale Unix sockets before Xray starts.

[Download Linux amd64-v1](https://github.com/Equinox-e/Caddy-SE/releases/tag/sandpiper-fe11d09d) · [Source and build](experimental/sandpiper) · [Benchmark](results/sandpiper) · [Every pair](results/sandpiper/pairs.md) · [Test on your server](benchmarks/sandpiper)

![Sandpiper results against Caddy with L4, both with stock Xray](results/sandpiper/savings.svg)

| Single-CPU lab, 24 paired passes | Median savings | Range |
|---|---:|---:|
| CPU time, front end + server Xray | 32.64% | 21.80–37.23% |
| Group peak memory | 40.47% | 22.52–47.46% |
| Overall p99 latency | 9.72% | 3.69–77.59% |

The reference is Caddy with L4. All pairs used stock Xray, identical verified payloads and a rate difference below 0.22%. Most runs changed the local transport as well as the front end. [Matched TCP and Unix comparisons](results/sandpiper/pairs.md) are included. Eight individual protocol p99 measurements increased. The public data comes from the isolated benchmark. Check module compatibility, socket ownership, restart behavior and memory limits before deployment.

## Previous release with nginx comparisons

**Siskin · ca6ea2af** runs Layer 4 routing, TLS and the HTTP/2 reverse proxy in one Caddy process. The VPN server stays on stock Xray. The benchmark measures the combined CPU time and peak memory of the proxy and its server-side Xray.

[Download Linux amd64 v2](https://github.com/Equinox-e/Caddy-SE/releases/tag/siskin-ca6ea2af) · [Source and build kit](experimental/siskin) · [Compare every pair](results/siskin/pairs.md) · [Run it yourself](results/siskin#repeat-the-benchmark) · [Русская инструкция](benchmarks/siskin)

![CPU, peak memory and overall p99 compared with nginx and the reference Caddy](results/siskin/savings.svg)

| Reference | Pairs meeting all targets | CPU saved | Peak memory saved | Overall p99 reduction |
|---|---:|---:|---:|---:|
| nginx | **8 / 8** | 20.94–24.67% | 22.63–27.12% | 2.18–21.67% |
| Caddy with L4 | **4 / 4** | 33.50–41.99% | 34.01–41.19% | 6.09–51.91% |

The ranges show individual runs with standard gRPC message boundaries. Each server group had one logical CPU. Each pair transferred the same number of verified bytes over 384 long-lived synthetic tunnels. Each protocol had 96 tunnels. The workload covers Vision, Trojan, gRPC and XHTTP at about 21 or 168 Mbit/s of bidirectional payload.

**Scope.** These figures describe the [tested routing layouts and settings](results/siskin), including an extra local TLS hop on the two references. Some individual Trojan and gRPC p99 measurements were higher in the repeat. The memory result uses the cgroup high-water mark. Idle memory was higher than nginx. Check the [per-protocol table](results/siskin/protocols.md) and [limitations](results/siskin#interpretation) before choosing a configuration.

The binary requires Linux **x86-64-v2**. Test module and configuration compatibility before changing a service. The build contains 118 registered modules. The reference Caddy has 173. The historical Dockerfiles and HTTP results below belong to their named builds.

## HTTP/1.1 release R1811

Caddy SE is an experimental Caddy build with a native Linux HTTP/1.1 TLS reverse proxy. R1811 shortens the ordinary HTTP response path and lets a pinned worker use its sibling CPU temporarily when scheduler wait rises. The repository includes the Caddy and Layer 4 sources, the benchmarked native worker source, the TLS patches and the tools used to send and verify the HTTP load.

[Linux release](https://github.com/Equinox-e/Caddy-SE/releases/tag/r1811) · [Run the benchmark](#run-on-your-server) · [HTTP methods and results](docs/HTTP.md) · [VPN comparison](docs/VPN.md) · [Build from source](docs/BUILD.md)

## XHTTP over HTTP/2

[Linux amd64 release](https://github.com/Equinox-e/Caddy-SE/releases/tag/xhttp-ead1040b) · [Source and local test](experimental/xhttp) · [Results and limitations](docs/XHTTP.md)

The ead1040b loopback router handles XHTTP and gRPC behind a TLS endpoint. In 12 paired tests with stock Xray, proxy CPU time fell by 10.6–34.1% and peak proxy memory by 57.0–64.9% compared with nginx. End-to-end p99 was lower in all 12. The comparison covers the internal proxy only.

## HTTP/2 and stock Xray

The [h2-32k release](https://github.com/Equinox-e/Caddy-SE/releases/tag/h2-32k) adds a native TLS 1.3 relay to an h2c backend. It passed 12 paired runs against nginx on HTTP/2 at 400 and 500 requests/s and VLESS/gRPC at 100 and 200 exchanges/s with stock Xray 26.6.27. Measured CPU was 30.2–54.9% lower and peak memory 24.4–69.4% lower at matched traffic. p99 was lower in every pair.

[HTTP/2 and gRPC results, charts and reproduction](docs/HTTP2.md) · [Full tables](docs/http2/table.md)

## Caddy SE vs nginx

R1811 used **26.8–42.2% less CPU** and **25.9–46.3% less peak cgroup memory** across six paired HTTP comparisons. Its p99 was lower in every pair. Delivered traffic differed by at most **0.011%**. An independent repeat at 100 requests/s passed in both execution orders.

![CPU and peak cgroup memory as a percentage of nginx for both orders at all three rates and the two short-response repeats](docs/charts/resources.png)

| Offered load | Response | Delivered MiB/s, SE / nginx | CPU reduction | Peak memory reduction | p99 ms, SE / nginx |
|---:|---:|---:|---:|---:|---|
| 100 r/s | 1 KiB | 0.09770 / 0.09770 | 26.8–29.7% | 28.3–28.9% | 0.492 / 3.965 · 0.610 / 0.792 |
| 700 r/s | 512 KiB | 349.98 / 349.94–349.96 | 34.9–42.2% | 32.4–46.3% | 4.129 / 5.599 · 4.149 / 104.792 |
| 6,000 r/s | 1 KiB | 5.8593 / 5.8593 | 29.6–30.3% | 25.9–27.2% | 0.333 / 0.422 · 0.359 / 0.909 |

The lab used nginx 1.31.8, 64 persistent TLS 1.3 connections and 20-second offered-load windows. Both proxies had two CPUs and 256 MiB. Caddy SE used a Unix origin socket and nginx used TCP loopback. CPU and memory covered the server cgroup, which also carried three synthetic control streams through stock Xray. The first nginx window at 100 r/s and the second at 700 r/s had elevated p99. The independent 100 r/s repeat measured 0.497 and 0.479 ms for Caddy SE, compared with 0.691 and 0.958 ms for nginx. [Full table and latency graph](docs/HTTP.md)

## Run on your server

The portable HTTP test needs a Linux x86-64 host with glibc 2.38 or later, Docker with BuildKit, Python 3.12 or later, OpenSSL, `nsenter`, `taskset`, and cgroup v2 with resettable `memory.peak`. Ubuntu 24.04 has the required userspace. Use eight available logical CPUs for the normal run or two for the smoke test.

```sh
git clone https://github.com/Equinox-e/Caddy-SE.git
cd Caddy-SE
base=https://github.com/Equinox-e/Caddy-SE/releases/download/r1811
curl -fsSLO "$base/caddy-se-r1811-linux-amd64.tar.gz"
curl -fsSLO "$base/SHA256SUMS"
sha256sum --ignore-missing -c SHA256SUMS
tar -xzf caddy-se-r1811-linux-amd64.tar.gz
sudo python3 benchmark/run.py --artifacts caddy-se-r1811-linux-amd64 --smoke --output smoke.json
sudo python3 benchmark/run.py --artifacts caddy-se-r1811-linux-amd64 --output local-results.json
```

The runner creates disposable containers with no external network interface, generates a local certificate and verifies every response. It records CPU time, cgroup peak memory, actual throughput and p99, including generator queue time. The HTTP-only runner uses a small launcher and loopback. Expect its absolute memory and latency to differ from the historical HTTP-plus-VPN measurements. [CPU placement, chart generation and methodology](docs/HTTP.md)

## Releases and source

The release includes the Linux worker, the load client and origin, and a loadable benchmark container. The downloadable worker and client differ from the measured ELFs only in equal-length redaction of local build paths. Both sets of SHA-256 hashes are recorded. The main Caddy image and the measured native worker use separate build entry points. [Build instructions](docs/BUILD.md) · [Artifact provenance](results/release-provenance.json)

This is a research release. The results apply to the documented workloads and configuration. The [VPN handoff comparison](docs/VPN.md) uses a separate earlier run with stock Xray.

[Apache-2.0](LICENSE) · [Third-party notices](THIRD_PARTY.md)
