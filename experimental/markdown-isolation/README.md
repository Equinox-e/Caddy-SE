# Optional Markdown process-isolation experiment

Research only; the root Dockerfile and normal product do not enable this overlay. [Results, scope and limitations](../../docs/VPN_MARKDOWN_ISOLATION.md).

The frontend keeps the same module and command inventory, including file-server/templates/admin, but avoids linking Goldmark/Chroma when built with `bedolaga_markdown_worker`. A sibling `caddy-markdown` process renders each Markdown operation with the original Caddy renderer options. The inline path remains in the prepared source without the tag. Derived rendering code is from Caddy, under [Apache-2.0](COPYING.Caddy); original source notices are retained.

Prepare a new output directory from this repository's unchanged reference source:

```sh
python experimental/markdown-isolation/prepare.py . /tmp/caddy-markdown-experiment
cd /tmp/caddy-markdown-experiment/cmd/bedolaga-caddy
mkdir -p /tmp/render-runtime
CGO_ENABLED=0 GOAMD64=v1 GOTOOLCHAIN=local go build -p 1 -trimpath -ldflags '-s -w' -o /tmp/render-runtime/caddy-markdown ./markdownworker
CGO_ENABLED=0 GOAMD64=v1 GOTOOLCHAIN=local go build -p 1 -trimpath -tags nobadger,nomysql,nopgx,bedolaga_markdown_worker -ldflags '-s -w' -o /tmp/render-runtime/caddy .
```

The reference qualification used Go 1.25.1; these commands are not a qualification of another toolchain or a complete container. The helper must be beside the frontend with the exact executable name `caddy-markdown`. The root Dockerfile does not install it. Preparation verifies reference/overlay hashes and reproduces all 835 qualified files; the destination must not already exist. Windows CRLF is accepted only if LF normalization matches the original qualified hash. The historical context omits one noncompiled Unicode file-server test fixture; complete core/OS/lint qualification remains open.

The prototype has two rendering slots and a 10-second deadline, and requires lifecycle/fault-injection/large-input/missing-helper work. Linux parent-death signaling is configured; non-Linux lifecycle is not equivalent. Full module inventory is not proof of full behavior equivalence.

Eight short dedicated VPN windows show 3.9–5.9% less whole RSS while HTTP/admin are idle and **no helper runs**; CPU and VPN p99 are inconsistent, and diagnostic first Markdown requests rise from about 4 to 16–17 ms. Active renderer CPU/RAM is not measured. Post-window Markdown bytes and HTTP admin reload are verified with the original three runtime PIDs. This per-request process design is not promoted. It is not evidence of production/nginx superiority or the full performance goal.
