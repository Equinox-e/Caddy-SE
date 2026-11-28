# Optional in-process rendering activation experiment

Research only; the root image/default source does not enable this overlay. [Results and limits](../../docs/VPN_RENDERER_ACTIVATION.md).

The normal module inventory and Markdown rendering stay inside Caddy. Embedded lexer/style initialization happens when templates or file-server browsing are provisioned, including reload; a direct Markdown call also prepares them. Ordinary file serving without browsing avoids the initial rendering footprint. There are no new rendering processes, deadlines, concurrency caps or user performance knobs.

The modified dependency's raw global registry has 21 handwritten entries before initialization and 292 afterwards. Read methods initialize automatically; direct field/global-lexer use needs explicit initialization/review. This is not a complete upstream Chroma Go-API compatibility promise. Current Caddy template/browse paths explicitly prepare dependencies. Added TestMain initialization ensures the original full regex/golden corpus is tested.

Prepare from the unchanged repository and the original Chroma v2.24.1 module directory:

```sh
python experimental/renderer-activation/prepare.py . /path/to/chroma-v2.24.1 /tmp/render-activation
cd /tmp/render-activation/source/cmd/bedolaga-caddy
CGO_ENABLED=0 GOAMD64=v1 GOTOOLCHAIN=local go build -p 1 -trimpath -tags nobadger,nomysql,nopgx -ldflags '-s -w' -o /tmp/caddy-activated .
```

The original R52 checks used Go1.25.1. R54 additionally builds both variants with Go1.27.2: the reference ELF reproduces the current image exactly; module inventories, both variants' templates/fileserver/VPN runtime tests and the modified Chroma full test corpus pass. A complete experimental image preserves the reference filesystem and runtime configuration except `/caddy`. These are build/source checks; they do not establish performance superiority.

The output must not exist. All reference/overlay hashes are checked; Windows CRLF is accepted only if normalization matches the qualified LF hash. The package now reproduces all 831 Caddy/1,115 module files, except two dependency paths normalized for the destination. R54 restores the noncompiled Unicode file-server test fixture omitted by the earlier reference context, and verifies the prepared package against the Go1.27.2 build source. Root Dockerfile integration, full core race/lint/multiplatform and custom/direct-global extension behavior remain open. Performance results and their scope are recorded separately.

Derived code retains Caddy [Apache-2.0](COPYING.Caddy) and Chroma [MIT](COPYING.Chroma) notices. No original XML assets or upstream test files are deleted/changed; extra tests explicitly cover activation and the full original corpus.

Eight short dedicated windows show less ordinary-profile Caddy RSS in all four pairs and 0.1–4.5% less whole RSS. CPU is mixed; VPN p99 improves for balanced traffic and worsens for XHTTP-heavy traffic. Post-window reload activates templates with original PIDs and identical Markdown. First request costs about 2–2.5 ms, while reload itself costs about 14–15 ms; work is moved into activation. Active-template resource/throughput superiority is not established. This is not promoted and does not prove production/nginx/full-goal superiority.

Current-Go1.27.2 full-image VPN and active HTTP component results: [R54–R56](../../docs/VPN_RENDERER_CURRENT_GO.md). Ordinary memory savings remain; active Markdown CPU/RSS/service tails worsen in all three pairs, and VPN tails do not establish an improvement. This optional overlay remains unpromoted.
