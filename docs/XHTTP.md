# XHTTP over HTTP/2 · ead1040b

[Router and fixture](../experimental/xhttp) · [Release](https://github.com/Equinox-e/Caddy-SE/releases/tag/xhttp-ead1040b)

Two independent series compared the same Linux amd64 executable with nginx 1.31.8, reversing CPU assignments within each workload. Stock Xray 26.7.28 provided the client and server path with TLS and ALPN h2. Each cell lists Caddy SE / nginx. CPU is cumulative proxy CPU time. Peak memory is the proxy cgroup high-water mark. Latencies include the full path. The maximum throughput difference across all 48 pairs was 0.013%. Client, server and TLS overhead outside the proxy cgroup is excluded from the resource figures.

|Series|Mode|Pair|Mbit/s|CPU ms|Peak MiB|CPU saved|Peak saved|p99 headers ms|p99 body ms|p99 total ms|Total change|
|---|---|---:|---|---|---|---:|---:|---|---|---|---:|
|1|packet-up 24/s|1|6.301 / 6.301|317.708 / 355.458|2.000 / 4.656|10.62%|57.05%|6.887 / 7.285|0.598 / 0.557|8.064 / 9.102|-11.40%|
|1|packet-up 24/s|2|6.301 / 6.301|311.541 / 350.270|2.000 / 4.898|11.06%|59.17%|7.024 / 8.348|0.397 / 0.399|8.071 / 9.362|-13.79%|
|1|packet-up 96/s|3|25.171 / 25.172|1088.036 / 1288.623|2.184 / 5.906|15.57%|63.03%|6.751 / 7.390|0.507 / 0.527|7.623 / 8.426|-9.53%|
|1|packet-up 96/s|4|25.172 / 25.171|1097.532 / 1280.946|2.188 / 5.895|14.32%|62.89%|6.939 / 7.445|0.504 / 0.555|7.753 / 8.319|-6.80%|
|1|stream-one|7|50.404 / 50.398|572.212 / 868.319|2.000 / 5.664|34.10%|64.69%|8.801 / 8.545|2.505 / 3.355|10.890 / 11.417|-4.62%|
|1|stream-one|8|50.402 / 50.399|572.403 / 855.424|2.000 / 5.633|33.09%|64.49%|8.505 / 8.581|2.566 / 3.077|11.076 / 11.594|-4.47%|
|2|packet-up 24/s|1|6.301 / 6.301|307.524 / 350.530|1.996 / 4.898|12.27%|59.25%|6.498 / 6.738|0.419 / 0.453|7.459 / 8.278|-9.90%|
|2|packet-up 24/s|2|6.301 / 6.301|300.835 / 346.614|2.000 / 4.898|13.21%|59.17%|6.679 / 8.176|0.423 / 0.466|7.702 / 9.252|-16.75%|
|2|packet-up 96/s|3|25.171 / 25.172|1108.690 / 1303.135|2.188 / 5.887|14.92%|62.84%|7.146 / 7.527|0.488 / 0.570|8.261 / 8.437|-2.08%|
|2|packet-up 96/s|4|25.172 / 25.171|1105.462 / 1320.107|2.184 / 5.895|16.26%|62.96%|7.222 / 7.534|0.540 / 0.572|8.345 / 8.546|-2.35%|
|2|stream-one|7|50.405 / 50.402|572.707 / 847.182|2.000 / 5.641|32.40%|64.54%|8.343 / 8.615|2.481 / 2.604|11.174 / 11.239|-0.58%|
|2|stream-one|8|50.406 / 50.404|574.210 / 840.241|2.000 / 5.691|31.66%|64.86%|8.005 / 8.970|2.722 / 2.909|10.509 / 11.731|-10.42%|

## What passed

Across 14 short synthetic pairs, four long pairs and six stock Xray pairs per series, all 48 reduced both CPU and peak memory by at least 10% at matching verified bytes. The primary metrics use full operations per direction for synthetic traffic and all three latency columns for Xray. Strict p99 passed in 15/24 and 17/24 pairs. Allowing up to 10% higher p99 per primary metric gave 24/24 twice. This tolerance is a practical threshold, not a statistical equivalence test.

With Xray, total p99 improved in 12/12 pairs. All three phases improved together in 10/12. Two 96/s attempts hit CPU quotas outside the proxy and were repeated. The first valid attempts were retained. On synthetic traffic, including additional header and body phases reduces the tolerance result to 18/24 in each series. Parallel GET body p99 was 25–51% higher even though total GET p99 was within 5%. These laboratory results do not predict whole-server resource savings.
