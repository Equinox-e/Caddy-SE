# HTTP benchmark

[Home](../README.md) · [Machine-readable results](../results/http.json) · [Build provenance](../results/release-provenance.json)

```mermaid
flowchart LR
    L[Absolute-rate TLS client] --> S[Caddy SE · two workers]
    L --> N[nginx · two workers]
    S -->|Unix stream| O[Fixed-body Go origin]
    N -->|TCP loopback| O
    R[Dedicated proxy cgroup] -. CPU time and peak memory .-> S
    R -. same limits .-> N
```

Each comparison has two serial execution orders, nginx → Caddy SE and Caddy SE → nginx. The worker card is shown twice because only one proxy runs in an individual window. Each service is capped at two CPUs and 256 MiB. The origin, 64-connection load client, and coordinator run outside the measured server cgroup. The historical run used eight logical CPUs on one Linux host with 20-second windows and three background synthetic VPN controls, one each for Reality, Trojan and XHTTP. The TCP front fixture used MTU 1500 and the nginx backend used loopback TCP. Both sides used HTTP/1.1 over TLS 1.3 with ChaCha20-Poly1305. The 700 r/s profile sends approximately 350 MiB/s because each reply is 512 KiB. Both small-response profiles use 1 KiB replies.

The client reuses the same 64 TLS connections and schedules requests against monotonic deadlines. Each body is verified. p99 is measured from scheduled start to completed response. It includes time queued behind another request on the same connection. CPU is the difference in server cgroup `usage_usec`. Peak RAM is `memory.peak` for the measurement window, measured after warm-up. To pass, both sides must deliver at least 99% of the requested rate with actual throughput within 0.5%, and Caddy SE must use at most 80% of the nginx CPU and memory and have p99 at most equal to nginx. No errors or cgroup throttling were recorded in the historical windows.

## All final comparisons

Each numeric pair is Caddy SE / nginx. The separate 100 r/s repeat was prompted by the 3.965 ms first nginx window. The 104.792 ms nginx result at 700 r/s is shown alongside the 5.599 ms reverse-order comparison. The absolute Caddy SE p99 was 4.129 and 4.149 ms at 700 r/s. The series measures delivered fixed loads, so it provides no maximum request-rate estimate.

![Absolute paired p99 in milliseconds on a logarithmic axis](charts/latency.png)

[Complete table](charts/table.md) · [JSON](../results/http.json) · [CSV](../results/http.csv)

## Reproduce a comparison

Use the commands in the [README](../README.md) on a test machine. The first two CPUs in `--cpus` serve the proxy, the next two serve the origin, the next two run the load client, the seventh runs the coordinator, and the eighth remains available. The host scheduler can still place other workloads on those CPUs. Choose a quiet server when comparing tail latency.

```sh
sudo python3 benchmark/run.py --artifacts caddy-se-r1811-linux-amd64 \
  --cpus 0 1 2 3 4 5 6 7 --rates 100 700 6000 --seconds 20 \
  --output local-results.json
python3 -m venv .venv
.venv/bin/pip install matplotlib
.venv/bin/python benchmark/plot.py local-results.json --output local-charts
```

`--smoke` runs four 2-second HTTP windows with overlapping CPU roles to verify the installation. Run the normal profile for comparisons. The portable runner uses `--network none`, loopback, the same load-client and origin implementations, the nginx release pinned by digest, and a lightweight launcher for the two native workers. It omits the historical VPN control streams and router, and its network topology differs from the historical MTU fixture. It reports its own results and retains every completed window in JSON. The chart script computes pass/fail from the measured local data. An alternate `--nginx-image` is useful for experimenting with another version and changes the baseline.

The images are local to the benchmark and the runner removes each test container on exit. Network ports are confined to the automatically created container namespace. Run with a recent Docker on a test host that allows opening and resetting its own `memory.peak` cgroup file.
