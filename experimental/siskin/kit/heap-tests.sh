#!/bin/sh
# From cmd/bedolaga-caddy. Use a fresh private destination.
set -eu
test "$#" = 4
kit=$1
build=$2
dest=$3
cpu=$4
for d in "$kit" "$build" "$dest";do
 case "$d" in /*) ;; *) echo 'absolute path required' >&2;exit 1;;esac
done
case "$cpu" in *[!0-9]*|'') exit 1;;esac
test "$(go env GOHOSTOS)" = linux
test "$(go env GOHOSTARCH)" = amd64
test "$(go env GOVERSION)" = go1.27.2
test -f ./.se-assets-b0112d1f/late.mod
umask 077
mkdir "$dest"
mkdir "$dest/dir" "$dest/empty"
openssl req -x509 -nodes -newkey rsa:2048 -days 1 -subj '/CN=localhost' \
 -addext 'subjectAltName=DNS:localhost' -keyout "$dest/key.pem" \
 -out "$dest/dir/cert.pem" >"$dest/openssl.log" 2>&1
printf 'test-only invalid PEM\n' >"$dest/invalid"
export SE_FIXTURE="$dest/dir/cert.pem"
export GOMAXPROCS=1 GOGC=32
export GORACE=atexit_sleep_ms=0
export CGO_ENABLED=1
for prog in trust registration lexers;do
 extra=-race
 src="$kit/heap_$prog"_test.go
 go test -c "$extra" -trimpath -modfile=./.se-assets-b0112d1f/late.mod \
  -overlay="$build/leaf/overlay.json" -o "$dest/$prog.test" "$src"
done
testmode(){
 file="$dest/missing"
 dir="$dest/empty"
 dbg=memprofilerate=0
 case "$2" in
  default) file=;dir=;;
  file|before|file-then-force) file="$SE_FIXTURE";;
  dir) dir="$dest/dir";;
  empty|empty-before) file=/dev/null;;
  missing) dir="$dest/missing-dir";;
  invalid) file="$dest/invalid";;
  force|force-before|force-then-clear) file="$SE_FIXTURE";dbg=memprofilerate=0,x509usefallbackroots=1;;
  *) exit 1;;
 esac
 GODEBUG="$dbg" SE_TEST_MODE="$2" SSL_CERT_FILE="$file" SSL_CERT_DIR="$dir" \
  taskset -c "$cpu" "$dest/$1.test" -test.v -test.count=1 -test.timeout=30s
}
for mode in default file dir empty missing invalid force;do testmode trust "$mode";done
for mode in file force before force-before empty empty-before file-then-force force-then-clear;do testmode registration "$mode";done
SE_LEXER_REFERENCE=89335b3fb111f37050174775cb2f6c31bd272aa42b3fa1ffde150298697c9327 \
 taskset -c "$cpu" "$dest/lexers.test" -test.v -test.count=1 -test.timeout=30s

