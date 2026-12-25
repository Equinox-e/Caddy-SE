#!/bin/sh
# Linux amd64. Use --pgo to train with the same XHTTP traffic mix.
set -eu
cd "$(dirname "$0")"
case "${1:-}" in ""|--pgo) ;; *) echo 'usage: sh build-unified.sh [--pgo]' >&2; exit 2;; esac
export SE_BUILD_EMBED=1
sh build.sh "$@"
cp router.env ../../cmd/bedolaga-caddy/router.env
cp libse_xhttp.a ../../cmd/bedolaga-caddy/
cd ../../cmd/bedolaga-caddy
CGO_ENABLED=1 GOAMD64=v1 go build -trimpath -tags nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp -ldflags "-s -w" -o ../../caddy-se-unified .
../../caddy-se-unified list-modules | grep -Fx se_xhttp
