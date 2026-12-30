# Run the Sandpiper workload

The [release report](../../results/sandpiper) compares Caddy with L4 and Caddy SE. Both arms include a server-side **stock Xray 26.7.28**. Use an isolated, disposable Linux benchmark machine. The included replay runs C → SE, then SE → C sequentially. The published experiment ran paired groups concurrently and exchanged their CPU assignments. This smaller runner reproduces the traffic and accounting scope with fresh ephemeral test identities. Scheduling, warmup, group lifetime and hardware can change the results.

## Check the archived measurements

From the repository root with Python 3.11 or newer, run `python3 -B results/sandpiper/audit.py` and `python3 -B results/sandpiper/render.py --check`. The first checks integrity, traffic, queue counters, CPU and peak memory. The second cross-checks each CSV row and regenerates the comparisons in memory.

## Generate configurations

Use a non-root account in a private environment with Python 3.11+, OpenSSL and an executable Xray. Generating files starts no listeners. It creates fresh test identities, a one-day local certificate, two proxy files and the Xray client and server configurations. The output directory must be new. Keep the generated files private.

```sh
cd benchmarks/sandpiper
python3 -I generate.py ./example /srv/lab/xray
```

Pair `S.json` with `server.json` and `C.json` with `serverT.json`. To test TCP on both sides, use `--tcp` and pair both with `serverT.json`. The proxy needs the synthetic certificate at the exact absolute path written by the generator. Each run needs a fresh private network and temporary directory. The generator validates the three Xray configurations with `xray run -test`.

## Run both orders

Use cgroup v2 with CPU and memory controllers, a kernel exposing `memory.peak`, systemd with delegation, at least two available logical CPUs and an ordinary account allowed to execute the three lab binaries. Put all files on a local executable filesystem visible to that user. The example uses `/srv/lab`. The driver refuses root, extra network interfaces and unrelated cgroups. It chooses the first available CPU for both server processes and the others for the client and generator. Select dedicated CPUs with systemd's `AllowedCPUs` if needed.

```sh
# Run as a non-root operator with sudo access on an isolated test machine.
sudo systemd-run --quiet --collect --wait --pipe \
  --unit="se-lab-$(date +%s)" --uid="$(id -u)" --gid="$(id -g)" \
  -p PrivateTmp=yes -p PrivateNetwork=yes -p Delegate=yes \
  -p LimitCORE=0 -p LimitNOFILE=4096 -p RuntimeMaxSec=360 \
  /usr/bin/python3 -I -B "$PWD/trial.py" \
  --reference /srv/lab/caddy-with-l4 --se /srv/lab/caddy-se \
  --xray /srv/lab/xray > trial.jsonl
```

The reference needs TLS, HTTP, h2c, and the Layer 4 SNI, ALPN, proxy and close modules. Check the [binary identities](../../experimental/sandpiper/build.json) when comparing to the published runs. The driver reports actual hashes, per-run JSON and the decision for each pair. The CPU window covers the generator run, while group peak memory includes startup. The front and server-side Xray share a fresh cgroup in each run. Test clients and the echo service run in a separate group. Failed integrity checks, throttling or process exits stop the trial. A failed performance threshold appears as `"passed": false`.

The default mode is `stream-one`. Use `--mode packet-up` for the alternate profile. The 16-address driver sends 2,560 exchanges across 256 tunnels in 40 seconds. Every request carries 640 bytes and expects 5,120 verified bytes. The local certificate is trusted only by the synthetic test processes. The test uses private loopback addresses and ephemeral credentials. It does not configure a public VPN or change existing system services.

## Other workload files

[Full generator](mix384.py) and [echo](keep.py) cover 384 tunnels at 80 exchanges/s for 48 seconds, using equal payloads in both directions. [many16](many16.py), [many21](many21.py) and [many256](many256.py) use [repeat32](repeat32.py). The archived configuration templates require the environment supplied by the generator. Only the 16-address variant has a standalone replay wrapper. In the archived runs, 03–04 used packet-up, 05–08 used stream-one, 09 used many256, 10–11 used many21, and 12–14 used many16.
