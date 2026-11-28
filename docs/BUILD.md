# Build and release artifacts

## Binary release

The release archive includes the native HTTP worker, the fixed-rate TLS load client and the fixed-body Go origin. It targets Linux amd64 with glibc 2.38 or later. The image asset contains the same worker and the launcher used by the portable HTTP benchmark.

```sh
docker load -i caddy-se-r1811-image-linux-amd64.tar.gz
sudo python3 benchmark/run.py --artifacts caddy-se-r1811-linux-amd64 \
  --se-image caddy-se-bench:b65fd7675e86 --output local-results.json
```

The binaries record source paths in debugging metadata and TLS diagnostic strings. The downloadable copies replace the local workspace prefix in place with equally long placeholders. File size and ELF layout are preserved. Historical and distribution hashes are listed in [release-provenance.json](../results/release-provenance.json).

## Rebuild the worker

Install a C/C++ toolchain, CMake, Ninja, Go, Perl, Python 3.12 or later, and `patch` on Linux amd64. The script downloads and checks pinned AWS-LC, llhttp and zlib archives. The worker uses the two patches in [`patches`](../patches), while the load client keeps upstream AWS-LC. Local compiler and dependency toolchain versions influence the resulting hashes.

```sh
python3 benchmark/build.py --output build-r1811 --jobs 2
sudo python3 benchmark/run.py --artifacts build-r1811 \
  --asset-manifest build-r1811/build-provenance.json --output rebuilt-results.json
```

## Base Caddy image

The top-level Dockerfile builds the Go Caddy command, Caddy Layer 4 and its native supervisor. The benchmark entry point above starts the native TLS worker directly. The official Xray executable is an optional separate input for the VPN image.

```sh
docker build -t caddy-se/caddy:local .
# Optional, after placing the stock Xray executable and assets in stock-xray/.
docker buildx build --load --build-context stock-xray=./stock-xray \
  -f Dockerfile.vpn -t caddy-se/vpn:local .
```
