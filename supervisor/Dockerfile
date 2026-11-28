FROM gcc:14-bookworm AS build
COPY supervisor/accept-handoff.c /src/accept-handoff.c
RUN gcc -O2 -Wall -Wextra -Werror -o /accept-handoff /src/accept-handoff.c
FROM debian:bookworm-slim
COPY --from=build /accept-handoff /usr/local/bin/accept-handoff
USER 10001:10001
ENTRYPOINT ["/usr/local/bin/accept-handoff"]
