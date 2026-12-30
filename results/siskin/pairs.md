# Every paired run

Numbers in each cell are Caddy SE / reference. The order assigns CPU 5 then CPU 6 in simultaneous runs. S is SE, N is nginx and C is the reference Caddy with L4. Sizes are KiB per direction. Main and Repeat use the same workload specification. The repeat uses the portable runner.

## nginx · 8/8 passed

| Series · KiB · order | Useful Mbit/s | CPU seconds | Peak MiB | Overall p99 ms | Pass |
|---|---:|---:|---:|---:|:---:|
| Repeat · 128 · NS | 167.798 / 167.795 | 13.131 / 17.431 | 103.516 / 141.648 | 14.505 / 18.518 | Yes |
| Repeat · 128 · SN | 167.798 / 167.798 | 13.448 / 17.101 | 103.898 / 142.562 | 15.312 / 18.022 | Yes |
| Main · 128 · NS | 167.795 / 167.797 | 13.648 / 18.055 | 102.941 / 138.832 | 15.570 / 17.454 | Yes |
| Main · 128 · SN | 167.798 / 167.794 | 13.633 / 17.893 | 103.699 / 141.391 | 15.587 / 17.491 | Yes |
| Repeat · 16 · NS | 20.976 / 20.976 | 6.325 / 8.106 | 83.059 / 107.359 | 35.027 / 36.072 | Yes |
| Repeat · 16 · SN | 20.975 / 20.976 | 6.262 / 7.920 | 82.805 / 107.645 | 35.287 / 36.075 | Yes |
| Main · 16 · NS | 20.976 / 20.975 | 6.882 / 9.127 | 83.809 / 108.543 | 35.585 / 36.846 | Yes |
| Main · 16 · SN | 20.976 / 20.976 | 6.960 / 8.877 | 82.246 / 108.996 | 36.049 / 37.355 | Yes |

## Caddy with L4 · 4/4 passed

| Series · KiB · order | Useful Mbit/s | CPU seconds | Peak MiB | Overall p99 ms | Pass |
|---|---:|---:|---:|---:|:---:|
| Main · 128 · CS | 167.788 / 167.631 | 13.627 / 20.705 | 103.781 / 157.258 | 15.589 / 32.417 | Yes |
| Main · 128 · SC | 167.797 / 167.797 | 13.647 / 20.522 | 102.422 / 156.633 | 13.659 / 18.055 | Yes |
| Main · 16 · CS | 20.975 / 20.976 | 6.433 / 11.090 | 83.242 / 140.391 | 35.220 / 38.122 | Yes |
| Main · 16 · SC | 20.975 / 20.976 | 6.419 / 10.716 | 83.121 / 141.344 | 36.007 / 38.342 | Yes |

## nginx · optional Tun 3 · 6/8 passed

| Series · KiB · order | Useful Mbit/s | CPU seconds | Peak MiB | Overall p99 ms | Pass |
|---|---:|---:|---:|---:|:---:|
| Repeat · 128 · NS | 167.800 / 167.798 | 12.582 / 16.653 | 71.172 / 144.238 | 13.664 / 15.415 | Yes |
| Repeat · 128 · SN | 167.792 / 167.802 | 12.809 / 16.151 | 71.621 / 142.445 | 15.515 / 15.270 | No |
| Main · 128 · NS | 167.799 / 167.800 | 12.953 / 17.494 | 71.273 / 142.797 | 15.631 / 18.822 | Yes |
| Main · 128 · SN | 167.801 / 167.799 | 13.448 / 17.343 | 71.027 / 140.883 | 16.503 / 18.823 | Yes |
| Repeat · 16 · NS | 20.976 / 20.976 | 6.351 / 8.061 | 78.301 / 108.895 | 34.936 / 36.099 | Yes |
| Repeat · 16 · SN | 20.976 / 20.976 | 6.347 / 7.738 | 78.672 / 107.660 | 35.274 / 35.914 | No |
| Main · 16 · NS | 20.975 / 20.976 | 6.234 / 8.321 | 77.922 / 106.844 | 35.100 / 36.591 | Yes |
| Main · 16 · SN | 20.976 / 20.976 | 6.830 / 8.675 | 78.664 / 108.535 | 35.762 / 36.180 | Yes |

## Caddy with L4 · optional Tun 3 · 4/4 passed

| Series · KiB · order | Useful Mbit/s | CPU seconds | Peak MiB | Overall p99 ms | Pass |
|---|---:|---:|---:|---:|:---:|
| Main · 128 · CS | 167.787 / 167.798 | 17.026 / 27.649 | 71.715 / 157.922 | 19.938 / 61.687 | Yes |
| Main · 128 · SC | 167.772 / 167.735 | 17.593 / 27.947 | 71.688 / 157.887 | 22.492 / 143.450 | Yes |
| Main · 16 · CS | 20.975 / 20.975 | 7.274 / 12.332 | 77.508 / 140.336 | 36.324 / 39.268 | Yes |
| Main · 16 · SC | 20.975 / 20.976 | 7.204 / 12.387 | 77.324 / 139.848 | 36.294 / 42.227 | Yes |
