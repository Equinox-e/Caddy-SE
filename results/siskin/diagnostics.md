# What the measurements show

[Aggregate results](pairs.md) · [Per-protocol p99](protocols.md) · [All counters](results.csv) · [Memory snapshots](baseline.csv)

## Server-side Xray

The same Xray executable ran in each server group. On 128 KiB transfers, the standard Siskin runs against nginx recorded 36.88–38.02% fewer context switches in Xray and 0.82–2.05% more read calls. For 16 KiB, both counts fell by 26.95–27.79% and 13.78–14.25% respectively.

Separate diagnostic runs on 128 KiB blocks observed 40–46 fewer reads with data per second and 55–64 more reads returning EAGAIN per second. Most extra empty reads were on the Vision and Trojan Unix sockets. About 71–73% of EAGAIN observations there fell between adjacent proxy writes separated by 0.1–1 ms. The observations are consistent with Xray draining the available bytes before the next write. An empty nonblocking read alone does not establish a context switch or packet loss. Instrumented runs were excluded from scoring.

## Memory

The combined group includes kernel memory charged to that cgroup. PSS and the group high-water mark answer different questions. Do not sum two process memory peaks from different times. The per-group `peak_MiB` columns are the comparison values.

Siskin can retain a TLS read buffer on up to 16 connections across short reads. Buffers belong to the same connection throughout. For a usual foreground launch from an absolute JSON path the reduced command tree cut allocations for that operation from 439 to 173. The measured live startup heap after GC fell from 1,605,912 to 1,557,384 bytes versus the preceding build. The idle footprint of the full group still varied across starts.

## Latency and repeatability

The reference and candidate run simultaneously and swap cores. Repeats share a host and scheduling can move tails on both sides. The large optional Tun 3 comparison with the Caddy reference included intervals when all eight processes became more expensive together. Inspect both orders separately. The standard rows keep gRPC boundaries intact. All raw aggregate rows used in these tables are included, including two optional comparisons which missed their thresholds. The release excludes client data and machine-specific deployment files.
