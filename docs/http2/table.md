# Paired results

Resource and delay columns show **Caddy SE / nginx**.

## HTTP/2

![HTTP/2 comparison](http2.png)

| Series | Rate | First | MiB/s | CPU seconds | Peak MiB | p99 ms | Result |
|---|---:|---|---:|---:|---:|---:|---|
| Initial | 400 | nginx | 199.998 / 199.986 | 28.994 / 41.543 | 3.809 / 12.453 | 4.003 / 13.297 | Pass |
| Initial | 400 | Caddy SE | 199.999 / 199.999 | 27.095 / 40.793 | 3.852 / 10.172 | 3.785 / 13.025 | Pass |
| Initial | 500 | nginx | 249.997 / 249.996 | 32.909 / 47.892 | 4.555 / 11.227 | 5.047 / 6.463 | Pass |
| Initial | 500 | Caddy SE | 249.997 / 249.897 | 33.120 / 53.246 | 4.254 / 11.801 | 6.549 / 58.260 | Pass |
| Repeat | 500 | Caddy SE | 249.995 / 249.994 | 32.609 / 49.550 | 4.695 / 11.434 | 4.644 / 15.037 | Pass |
| Repeat | 500 | nginx | 249.997 / 249.996 | 33.404 / 49.728 | 3.895 / 10.328 | 4.698 / 6.954 | Pass |
| Repeat | 400 | Caddy SE | 199.999 / 199.999 | 28.076 / 40.942 | 6.355 / 10.672 | 4.439 / 34.755 | Pass |
| Repeat | 400 | nginx | 200.000 / 199.991 | 27.777 / 40.314 | 3.934 / 9.645 | 3.597 / 4.160 | Pass |

## VLESS/gRPC

![VLESS/gRPC comparison](grpc.png)

| Series | Rate | First | MiB/s | CPU seconds | Peak MiB | p99 ms | Result |
|---|---:|---|---:|---:|---:|---:|---|
| Initial | 100 | nginx | 50.007 / 50.004 | 14.075 / 27.786 | 14.785 / 19.969 | 5.925 / 10.918 | Pass |
| Initial | 100 | Caddy SE | 50.007 / 50.004 | 14.565 / 27.140 | 15.277 / 20.195 | 5.863 / 9.256 | Pass |
| Initial | 200 | nginx | 100.004 / 99.995 | 24.868 / 51.516 | 14.570 / 20.504 | 6.394 / 12.338 | Pass |
| Initial | 200 | Caddy SE | 100.005 / 99.996 | 24.295 / 53.898 | 14.320 / 25.082 | 6.560 / 351.302 | Pass |
