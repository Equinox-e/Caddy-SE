#!/bin/sh
set -eu
cd "$(dirname "$0")"
set -a
. ./router.env
set +a
exec ./caddy-se-xhttp -listen "${LISTEN:-127.0.0.1:7662}" -grpc "${GRPC:-127.0.0.1:7664}" -xhttp "${XHTTP:-127.0.0.1:7664}" -fallback "${FALLBACK:-127.0.0.1:7661}" -grpc-prefix "${GRPC_PREFIX:-/grpc/}" -xhttp-path "${XHTTP_PATH:-/transport.js}" -direct-h2 on -direct-front on -join-xhttp-streams on -inline-streams xhttp-duplex-packet-download -eager-xhttp-upload on -coalesce-packets on
