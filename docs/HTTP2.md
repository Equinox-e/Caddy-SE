# HTTP/2 and stock Xray benchmark

The [h2-32k Linux amd64 release](https://github.com/Equinox-e/Caddy-SE/releases/tag/h2-32k) contains the native relay, launcher, h2c fixture and load tools. The relay terminates TLS 1.3 with ALPN h2 and forwards HTTP/2 to a single h2c backend. It uses readv to place DATA payload around outgoing frame headers, reserves one bounded read-ahead buffer per connection, and passes up to 32 KiB to each SSL_write call.

[Paired tables and figures](http2/table.md) · [Raw window data and timings](../results/http2) · [Checksums and dependency pins](../results/h2-release-provenance.json)

~~~mermaid
flowchart LR
    client["Client"] -->|"HTTP/2 over TLS 1.3"| proxy["Caddy SE or nginx"]
    proxy -->|"h2c over Unix socket"| origin["HTTP/2 fixture or stock Xray server"]
~~~

For VLESS/gRPC, the generator connects through a stock Xray client. The proxy terminates four TLS connections to that client. Server-side Xray serves 16 duplex streams over gRPC on the Unix socket and forwards them to a synthetic echo origin. The measured cgroup includes the proxy and server-side Xray 26.6.27. The generator, client-side Xray and echo origin run outside it.

## Measured results

One image passed all 12 paired comparisons at less than 0.05% throughput difference. HTTP/2 was repeated with the opposite starting order. Each window scheduled 45 seconds of requests with a byte-checked 512 KiB response.

| Workload | Pairs | CPU reduction | Peak memory reduction | Caddy SE p99 | nginx p99 |
|---|---:|---:|---:|---:|---:|
| HTTP/2 at 400 requests/s | 4 | 30.2–33.6% | 40.4–69.4% | 3.60–4.44 ms | 4.16–34.75 ms |
| HTTP/2 at 500 requests/s | 4 | 31.3–37.8% | 58.9–64.0% | 4.64–6.55 ms | 6.46–58.26 ms |
| VLESS/gRPC at 100 exchanges/s | 2 | 46.3–49.3% | 24.4–26.0% | 5.86–5.92 ms | 9.26–10.92 ms |
| VLESS/gRPC at 200 exchanges/s | 2 | 51.7–54.9% | 28.9–42.9% | 6.39–6.56 ms | 12.34–351.30 ms |

The ranges summarize different windows. The pass criteria apply to each pair individually. The nginx spike at 200 exchanges/s is visible in the raw data. The HTTP/2 repeat also passed at nginx p99 of 4.16 ms and 6.95 ms at 400 and 500 requests/s, respectively. These results cover the tested reverse-proxy profiles.

![HTTP/2 CPU, memory and p99](http2/http2.png)

![Stock Xray VLESS/gRPC CPU, memory and p99](http2/grpc.png)

## Reproduce on Linux

Use Linux amd64, glibc 2.38 or later, Python 3.12 or later, eight available logical CPUs, Docker, OpenSSL, ss, taskset and nsenter. Docker needs cgroup v2 with resettable memory.peak. Run from the repository checkout at tag h2-32k.

~~~sh
curl -fLO https://github.com/Equinox-e/Caddy-SE/releases/download/h2-32k/caddy-se-h2-32k-linux-amd64.tar.gz
curl -fLO https://github.com/Equinox-e/Caddy-SE/releases/download/h2-32k/SHA256SUMS
sha256sum --check SHA256SUMS
tar -xzf caddy-se-h2-32k-linux-amd64.tar.gz

sudo python3 benchmark/run-h2.py --assets caddy-se-h2-32k-linux-amd64 --output smoke --smoke
sudo python3 benchmark/run-h2.py --assets caddy-se-h2-32k-linux-amd64 --output local-h2
~~~

The runner verifies the bundle and pins the base image, nginx and official Xray ZIP. It launches each proxy in a container with its own network namespace and no external network. Use **--suite http2** or **--suite grpc** to run one workload. **--base-archive** and **--xray-archive** accept local copies for use with a preloaded nginx image.

The default CPU placement uses the first eight available CPUs. Use **--cpus 5 6 2 3 7 8 9 4** to match the measurement when those CPUs are available. The roles are two proxy CPUs, two origin CPUs, two client CPUs, a coordinator and a spare. Each proxy uses a two-CPU quota and 256 MiB without swap. HTTP/2 uses eight TLS connections. Both gRPC arms set the same 16 MiB Go memory limit for server-side Xray. The smoke run checks the protocol paths with short windows.

~~~sh
python3 -m venv .venv
.venv/bin/pip install matplotlib
.venv/bin/python benchmark/plot-h2.py local-h2 --output local-h2/figures
~~~

Scheduled p99 includes the wait to start a request. CPU time and peak memory come from the cgroup. The generated table requires 99% of offered load, at most 0.5% throughput difference, no errors or CPU throttling, at least 20% less CPU time and peak memory, and p99 no higher than nginx.

## Source and provenance

The [relay](../experimental/native-http2/relay-h2c.c), [launcher](../benchmark/native-h2-balanced-launcher.c), [fixture](../benchmark/h2-origin/main.go) and [AWS-LC patch](../experimental/native-http2/aws-lc-h2-release.patch) are included. Build them using a C/C++ toolchain, CMake, Ninja, Perl, patch, Python and Go 1.24 or later.

~~~sh
python3 benchmark/build-h2.py --output build-h2
~~~

Compiler, system libraries and build paths affect binary hashes. Use the release bundle to reproduce the measured configuration. Release binaries replace local path strings with equal-length placeholders where needed. The release worker preserves the measured ELF layout and machine-code bytes. Provenance records the measurement and distribution hashes. The public bundle passed Linux smoke checks on both protocol paths.
