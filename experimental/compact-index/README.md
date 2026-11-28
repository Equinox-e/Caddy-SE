# Compact lexer metadata — research prototype

This independent experiment generates JSON metadata for the same 275 Chroma 2.24.1 XML lexers with the original parser. A small embedded-data loader decodes it once during initialization. Registry order, analyser compilation, glob validation, lazy XML rules and tokenization use the existing paths. Every XML asset, handwritten lexer and style remains unchanged. The typed-index and deferred-style overlays are not included; the root product build does not enable this overlay.

`manifest.json` pins the original inputs and five overlay files. The generator retains every exported Config field, including nil slices, flags, MIME types, priorities and analyser patterns/scores. All 275 configs are compared with the original XML parser, together with registry order/lookup, MIME matching and concurrent token streams. Chroma's complete original license is preserved in `COPYING.Chroma` and the prepared module's `COPYING`.

With Python 3.9 or newer and an already available unmodified module:

```sh
python3 experimental/compact-index/prepare.py /path/to/chroma/v2@v2.24.1 /path/to/new/chroma-compact
cd /path/to/new/chroma-compact
go test -p 1 ./...
CGO_ENABLED=1 go test -race -p 1 . ./lexers
go test -p 1 -run '^$' -bench '^BenchmarkMetadata' -benchtime=200ms -benchmem ./lexers
```

To regenerate the data, run the generator from the original module directory:

```sh
go run /absolute/path/to/experimental/compact-index/generate.go /path/to/chroma/v2@v2.24.1 > /path/to/metadata_index.json
```

Use a separate Caddy checkout to select the prepared module with a local `replace github.com/alecthomas/chroma/v2 => /path/to/new/chroma-compact` in the main build module and in the core module when testing it independently. This is a development dependency selection, not a production configuration or runtime tuning instruction.

Qualification used Go 1.25.1 for both baseline and prototype. Complete upstream module/golden tests, root/lexers race checks, all-config comparisons, a complete Caddy build and VPN runtime tests passed. Reproduction matches all 1,113 prepared module files; the generator reproduces the JSON exactly. Startup tracing reduces lexer-package initial allocated bytes from 2,636,848 to 778,056. The JSON decode microbenchmark explicitly includes the new parsing work; the cached-constructor benchmark alone excludes it.

Eight dedicated VPN comparison windows did not establish a consistent Caddy RSS or latency improvement. **No integration or full-image promotion.** Code and evidence remain available for research. Full scope, tradeoffs and results: [VPN_COMPACT_INDEX.md](../../docs/VPN_COMPACT_INDEX.md).
