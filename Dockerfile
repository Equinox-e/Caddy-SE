FROM golang:1.27.2-bookworm AS build
WORKDIR /src
COPY caddy-l4/ ./caddy-l4/
COPY caddy-core/ ./caddy-core/
COPY cmd/ ./cmd/
COPY supervisor/ ./supervisor/
WORKDIR /src/cmd/bedolaga-caddy
ENV CGO_ENABLED=0 GOAMD64=v1 GOTOOLCHAIN=local
RUN go version && go build -p 1 -trimpath -tags nobadger,nomysql,nopgx -ldflags '-s -w' -o /out/caddy . && go clean -cache -modcache
RUN gcc -static -O2 -Wall -Wextra -Werror -o /out/accept-handoff /src/supervisor/accept-handoff.c
RUN gcc -static -O2 -pipe -std=c11 -Wall -Wextra -Werror -Wno-misleading-indentation -o /out/native-router /src/supervisor/native-router.c
# Copy a complete root tree: nested directory metadata survives legacy COPY.
# This avoids BuildKit-only --chmod while keeping /tmp writable for UID10001.
RUN mkdir -p /rootfs/tmp /rootfs/data /rootfs/etc/ssl/certs && \
    chmod 1777 /rootfs/tmp && chown 10001:10001 /rootfs/data && \
    cp /out/caddy /out/accept-handoff /out/native-router /rootfs/ && \
    cp /etc/ssl/certs/ca-certificates.crt /rootfs/etc/ssl/certs/
FROM scratch
COPY --from=build /rootfs/ /
USER 10001:10001
ENV XDG_CONFIG_HOME=/data/config XDG_DATA_HOME=/data/assets
ENTRYPOINT ["/caddy"]
CMD ["run", "--config", "/config/caddy.json"]
