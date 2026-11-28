# VPN handoff benchmark

[Home](../README.md) · [Result data](../results/vpn-matched-nginx.json)

This earlier comparison uses the FD-handoff implementation, official nginx 1.28.0 stream and the same stock Xray 26.6.27 in both stacks. Each variant ran three windows per traffic mix, with 333 physical connections and fixed per-connection pacing for 120 seconds. CPU and RSS cover the full server stack. Values are medians, p99 is an upper histogram bin, and traffic is actual delivered Mbit/s.

```mermaid
flowchart LR
    C[Reality / Trojan / XHTTP client] --> F[Caddy SE Layer 4]
    F -->|Accepted socket handoff| X[Stock Xray]
    C --> N[nginx stream]
    N -->|TCP relay and PROXY header| Y[Stock Xray]
```

| Traffic mix | Delivered Mbit/s, SE / nginx | CPU cores, SE / nginx | Peak RSS MiB, SE / nginx | p99 upper ms, SE / nginx |
|---|---:|---:|---:|---:|
| Even mix | 174.587 / 174.586 | 0.410 / 0.580 | 123.22 / 106.00 | 1.5 / 3 |
| XHTTP-heavy | 174.587 / 174.587 | 0.337 / 0.514 | 130.82 / 117.16 | 1 / 1 |

The handoff stack used about 29–34% less CPU at matched delivered load and had 12–16% higher peak RSS. The original client address and delivered payload were checked. This is an earlier VPN measurement, separate from the R1811 HTTP results. The load is a documented tested level and gives no estimate of maximum VPN capacity.

## VPN fixture on a disposable host

The archived runner uses a dedicated Linux cgroup-v2 test host with Docker, Go, GCC, Python, `iproute2`, an official Xray 26.6.27 binary, and separately supplied candidate and reference Caddy images. The setup reserves `/opt/bedolaga-bench` and `/opt/bedolaga-client` and adds the `bedolaga-load` network namespace and veth pair. These paths and environment names are part of the existing fixture interface. Verify they are free before setup. This suite was not rerun against the publication image.

```sh
sudo env XRAY_BINARY=/absolute/path/to/xray sh benchmarks/setup-vpn.sh
sudo env BEDOLAGA_IMAGE_CANDIDATE=caddy-se/caddy:local \
  python3 benchmarks/run-vpn.py fd-handoff-lean-v1 333 balanced 120
sudo python3 benchmarks/run-vpn.py nginx-stream-v1 333 balanced 120
# Repeat the two variants in reverse order. Use xhttp-heavy for the other mix.
```

The archived comparison depended on its exact historical images. A rebuilt candidate tests your current image. Take down the disposable test host after use.
