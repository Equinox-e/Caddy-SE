# Sandpiper · single-CPU VPN benchmark

**24 of 24 paired passes** met the target for verified throughput, group CPU time, peak memory and overall p99. All 12 reported scenarios use the final one-CPU SE profile. The reference is Caddy with Layer 4. The figures include the stock server-side Xray on both sides. They describe a controlled loopback lab.

[All paired readings](pairs.md) · [Per-protocol p99](protocols.md) · [CSV](results.csv) · [Audit inputs](evidence) · [Replay](../../benchmarks/sandpiper) · [Build](../../experimental/sandpiper)

![Savings in CPU, memory and overall p99 for each pair](savings.svg)

| Savings vs Caddy with L4 | Lowest | Median | Highest |
|---|---:|---:|---:|
| Group CPU time | 21.80% | 32.64% | 37.23% |
| Group peak memory | 22.52% | 40.47% | 47.46% |
| Overall p99 | 3.69% | 9.72% | 77.59% |

## How to read the numbers

Each of the two server groups had one logical CPU. The second pass swapped the CPU assignments. Each pair transferred the same number of checked bytes. The maximum absolute rate gap was 0.213%. The decision rule requires a rate gap at most 0.5%, both CPU time and group peak memory at least 20% lower, and overall p99 no higher. Peak memory is the **group cgroup high-water mark**. Adding independent process peaks would count peaks that can occur at different times.

The generator verified 153,600 application exchanges across both sides. The workload splits tunnels equally among Vision, Trojan, gRPC and XHTTP. In each lane a single front end handles L4, TLS and the HTTP/2 reverse proxy. Xray accepts PROXY v2 on the two L4 hops. In most pairs SE uses Unix sockets and the control uses TCP. Protocol mix, transport choice, Go runtime settings and Linux scheduling all affect the result. The matched-transport rows help separate those effects.

| Scenario | Tunnels | Request / response | Target | L4 hops on reference → SE |
|---|---:|---:|---:|---|
| 03–04 | 384 | 2 / 2 or 16 / 16 KiB | 2.62 or 20.97 Mbit/s | TCP → Unix |
| 05, 08 | 384 | 128 / 128 KiB | 167.77 Mbit/s | TCP → Unix |
| 06 | 384 | 128 / 128 KiB | 167.77 Mbit/s | TCP → TCP |
| 07 | 384 | 128 / 128 KiB | 167.77 Mbit/s | Unix → Unix |
| 09, 10, 12, 14 | 256 | 640 / 5,120 B | 2.95 Mbit/s | TCP → Unix |
| 11, 13 | 256 | 640 / 5,120 B | 2.95 Mbit/s | TCP → TCP |

Cases 03–08 run for 48 seconds at 80 exchanges per second. Cases 09–14 run for 40 seconds at 64 per second. Each tunnel carries ten exchanges. Cases 12–14 reached 192 front and 64 internal h2c connections. Case 14 repeats case 12. Scenario numbers retain the original identifiers for auditability.

**Limits.** Aggregate p99 improved in all 24 comparisons. [Eight of 96 protocol-level p99 measurements increased](pairs.md#where-a-protocol-p99-increased). Two passes cannot establish the statistical significance of individual differences. The largest aggregate reduction coincided with a reference latency spike. Live Internet traffic, user churn and idle resource costs can differ. The [nginx comparison](../siskin) belongs to the earlier Siskin release.

## Verify without network access

Run `python3 -B audit.py` and `python3 -B render.py --check` from this directory. The [evidence](evidence) contains the numeric fields used to recompute the decisions. The CSV includes separately sampled connection and descriptor counts. The rendering script checks the CPU, memory, throughput, protocol values and overall latency for every pair. Use Python 3.11 or newer with assertions enabled.

## Recovery

In the isolated forced-stop test, stopping Xray interrupted the transfers on that process. The [pre-start check](../../experimental/sandpiper/qa/socket_prestart.py) refused to remove live sockets, removed zero files after graceful shutdown and removed two stale sockets after a forced stop. One Caddy SE process completed 48 synthetic exchanges before the interruptions and 48 after each restart. The test validates availability for new connections after recovery. Keep an independent TCP rollback plan when moving a service.
