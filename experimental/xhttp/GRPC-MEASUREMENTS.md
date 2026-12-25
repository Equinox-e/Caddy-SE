# Unified gRPC measurements

## What the tests cover

The SE executable is the standard-linker build of `63ac57e`, with SHA-256 `4c332a422cec067e71941c30285ddf147b5fc4f519b3252dba5882a136427d87`. The server runs one SE process with TLS, the Layer 4 matcher, the website and the embedded HTTP/2 router. The Xray server runs as a separate unmodified process. The comparison uses Caddy 2.11.4 plus Layer 4 0.1.1 and nginx 1.31.8. Each server group including its own Xray shares a single logical CPU. Each pair runs simultaneously in two private network namespaces. The second pass swaps the assigned logical CPUs.

The stock Xray 26.7.28 client, synthetic driver and echo endpoint have separate CPUs outside the measured server cgroup. ECDSA P-256 certificates, host routing and loopback backends are common to each pair. The SE dedicated HTTP/2 handler uses rustls and explicit PEM files. The controls pass traffic from an SNI listener to a local TLS listener with the PROXY protocol, then use an HTTP/2 upstream. The nginx configuration uses unbuffered `proxy_pass` with `proxy_http_version 2` and eight idle upstream keepalives. The results include the different connection topologies. They do not predict performance against a dedicated nginx TLS port without the SNI hop.

A warmup sends 12 exchanges each through XHTTP, gRPC, Vision and Trojan. The measured workload consists entirely of gRPC tunnels carrying synthetic HTTP traffic. Each driver targets 80 exchanges per second over 36 seconds. There are 96 reusable slots, 10 exchanges per tunnel and 288 tunnels per measurement. HTTP/2 multiplexing means these counts describe application sessions. Multiple sessions can share one TCP socket. In bundle60, peak simultaneous in-flight exchanges ranged from two to four. This is a fixed-rate test below saturation. A 128 KiB upload and an identical verified response give 720 MiB of payload per server. The harness checks the response sequence, content and source address at Xray. Total latency includes setup on the first request. The two other p99 metrics measure the time from the request to response headers and the time to read the response body. Phase percentiles cannot be added.

## Read the data

Run `python3 score-grpc.py` from this directory to recompute the comparisons in [grpc-pairs.csv](grpc-pairs.csv). Run `python3 test_score_grpc.py` for the checks on missing pairs, traffic, latency phases and CPU assignments. These commands analyze the stored measurements offline. They do not start a live load test.

* S is SE with proxy GOGC=25, the optional Linux readiness relay and deferred Markdown initialization. C and N identify stock Caddy and nginx. The order of letters gives the roles on CPUs 5 and 6.
* The GC column always shows server Xray settings in SE/control order. The Xray GC setting applies only to the server process. Client settings stay unchanged. `unset` means that no GOGC override was supplied to that Xray process.
* Compare baseline, fair40 and fair60 to measure the proxy change with matching Xray settings. The bundle rows show a joint configuration change. Tuning Xray can also benefit other proxies.
* Scores are percentage changes from the paired control. Negative numbers indicate reduced consumption or latency. Passing requires at least 20% lower combined CPU time and combined peak memory, traffic within 0.5%, equal verified payloads, zero CPU throttling and no regression of any measured p99. Require both CPU assignments to pass.
* Peak memory uses cgroup v2 memory.peak on the complete server group. It is reset and read on the same open descriptor after warmup. File pages charged to another group may be absent. The additional PSS metric is the maximum sampled sum of proportional resident memory across server processes, including mapped files. Samples about 0.48 seconds apart can miss short peaks. PSS and the cgroup peak measure different things and must not be added.

## Scope of the improvement

With the default server Xray settings, SE saved 27.2–28.3% in CPU time versus nginx and 33.5–33.9% versus stock Caddy. Neither pair of comparisons reached the memory target. In two separate trials using identical SE executables, changing only Xray GOGC to 40 reduced the whole-group peak by 65.0–65.5% and increased whole-group CPU time by 9.3–9.7%. One of the bundle40 comparisons with nginx saved only 18.9% CPU.

With Xray GOGC=60 on the SE side and unchanged Xray settings on the controls, the four bundle60 pairs reached the targets. Relative to nginx, the observed CPU savings were 25.0% and 21.2%, with a 62.2% and 60.1% lower cgroup peak. The respective p99 values were 10.63 vs 18.71 ms and 9.53 vs 11.35 ms. The two samples provide limited evidence under variable host load. This result is specific to the tested deployment and synthetic gRPC workload.

When *both* Xray servers use GOGC=60, SE saves 31.9–33.0% CPU and 31.3–33.2% peak memory against Caddy. Against nginx the CPU savings are 24.6–25.5%, but the cgroup peak falls by only 9.9–11.0%. The SE group's maximum sampled PSS is 39.0–41.0% higher than nginx. In particular, changing the proxy alone has not met a 20% memory target against nginx. Different machine loads, file-cache residency and the first request on each tunnel can all affect these short samples.

No GC override is installed by this experiment. Keep proxy and Xray settings scoped to their respective processes. Measure sustained workloads, tail latency, memory pressure and the actual mix of services before choosing a value.
