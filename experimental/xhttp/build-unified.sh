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
export CGO_ENABLED=1 GOAMD64=v1
tags=nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp
if [ "${SE_NONBLOCKING:-0}" = 1 ]; then
    SE_READY_RELAY=1
fi
if [ "${SE_READY_RELAY:-0}" = 1 ]; then
    tags="$tags,se_ready"
fi
if [ "${SE_NONBLOCKING:-0}" = 1 ]; then
    tags="$tags,se_nonblocking"
fi
# Include the exact library digest in the Go build key, even when only
# the Rust implementation changed. Verify the TLS handshake before install.
digest=$(sha256sum libse_xhttp.a | cut -d' ' -f1)
export CGO_CFLAGS="${CGO_CFLAGS:-} -DSE_XHTTP_LIB_$digest"
set --
if [ "${SE_DEFER_TEXT:-0}" = 1 ]; then
    SE_DEFER_MARKDOWN=1
fi
if [ "${SE_DEFER_MARKDOWN:-0}" = 1 ]; then
    assets=$(mktemp -d ./.se-assets-XXXXXXXX)
    trap 'rm -rf -- "$assets"' EXIT
    python3 ../../experimental/xhttp/defer-markdown.py "$assets" "$tags"
    if [ "${SE_DEFER_TEXT:-0}" = 1 ]; then
        python3 ../../experimental/xhttp/defer-text.py "$assets"
    fi
    set -- "-modfile=$assets/assets.mod" "-overlay=$assets/overlay.json"
    if [ "${SE_DEFER_TEXT:-0}" = 1 ]; then
        go test "$@" -count=1 -trimpath -tags "$tags" -run '^TestSETextFirstUse$' .
    fi
fi
if [ "${SE_READY_RELAY:-0}" = 1 ]; then
    go test "$@" -count=1 -trimpath -tags "$tags" -run '^Test(Ready|ProxyFastPath)' github.com/mholt/caddy-l4/modules/l4proxy
fi
go test "$@" -count=1 -trimpath -tags "$tags" -run '^TestSE' github.com/caddyserver/caddy/v2/modules/caddyevents github.com/caddyserver/caddy/v2/modules/caddytls github.com/mholt/caddy-l4/layer4 github.com/mholt/caddy-l4/modules/l4tls .
go build "$@" -trimpath -tags "$tags" -ldflags "-s -w" -o ../../caddy-se-unified .
../../caddy-se-unified list-modules | grep -Fx se_xhttp
../../caddy-se-unified list-modules | grep -Fx layer4.handlers.se_tls
