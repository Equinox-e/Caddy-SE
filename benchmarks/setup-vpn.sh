#!/bin/sh
# Disposable Linux/cgroup-v2 benchmark host only. Docker, Go, GCC required.
set -eu
test "$(id -u)" = 0
test ! -e /opt/bedolaga-bench
test ! -e /opt/bedolaga-client
: "${XRAY_BINARY:?Path to official Xray26.6.27 binary}"
mkdir -m 0755 /opt/bedolaga-bench
mkdir -m 0700 /opt/bedolaga-client
mkdir /opt/bedolaga-bench/bin /opt/bedolaga-bench/configs /opt/bedolaga-bench/results
cp benchmarks/vpn-fixture.py benchmarks/vpn-support.txt /opt/bedolaga-bench/
cp benchmarks/vpn-worker.py /opt/bedolaga-client/
cp "$XRAY_BINARY" /opt/bedolaga-bench/bin/xray-prod
cp "$XRAY_BINARY" /opt/bedolaga-client/xray-prod-linux
go build -trimpath -o /opt/bedolaga-bench/bin/bench benchmarks/origin.go
go build -trimpath -o /opt/bedolaga-client/vpn-generator benchmarks/generator.go
gcc -O2 -Wall -Wextra -Werror -o /opt/bedolaga-bench/bin/accept-handoff-multi-cache-v3 supervisor/accept-handoff.c
chmod 0755 /opt/bedolaga-bench/bin/* /opt/bedolaga-client/xray-prod-linux /opt/bedolaga-client/vpn-generator
ip netns add bedolaga-load
ip link add bedolaga-host type veth peer name bedolaga-client
ip link set bedolaga-client netns bedolaga-load
ip addr add 198.18.10.1/30 dev bedolaga-host
ip link set bedolaga-host up
ip netns exec bedolaga-load ip link set lo up
ip netns exec bedolaga-load ip link set bedolaga-client name eth0
ip netns exec bedolaga-load ip addr add 198.18.10.2/30 dev eth0
ip netns exec bedolaga-load ip link set eth0 up
printf 'Benchmark namespace created; no default route/sysctl/firewall changes.\n'
