# Indexed Chroma lexer metadata — research prototype

This independent experiment preserves the 275 XML lexer assets and every handwritten lexer, and generates a typed metadata index from the original Chroma 2.24.1 parser. Global registry construction uses that index. Glob validation, analyser compilation, rule loading, tokenization and registration order retain the existing code paths. All styles and templates remain unchanged. The separate deferred-style experiment is not included, and the root product build does not enable either overlay.

`overlay/` contains four modified/generated source and test files. `manifest.json` pins the original inputs and overlay bytes. `generate.go` regenerates metadata from an unmodified module using `chroma.NewXMLLexer`, including nil slices, analyser patterns/scores, flags, MIME types and priorities. Tests compare every config with the original XML parser, ordered names/aliases and MIME lookup, then exercise concurrent tokenization. The complete root-module upstream suite includes the existing lexer golden and formatter tests. Chroma's original license is retained in `COPYING.Chroma` and every prepared module's original `COPYING`.

With Python 3.9 or newer and an already available, unmodified module:

```sh
python3 experimental/lexer-index/prepare.py /path/to/chroma/v2@v2.24.1 /path/to/new/chroma-indexed
cd /path/to/new/chroma-indexed
go test -p 1 ./...
CGO_ENABLED=1 go test -race -p 1 . ./lexers
go test -p 1 -run '^$' -bench '^BenchmarkMetadata' -benchtime=200ms -benchmem ./lexers
```

Use a separate Caddy source checkout to add a local `replace github.com/alecthomas/chroma/v2 => /path/to/new/chroma-indexed` to the main build module, and to the core module when testing it independently. This selects an experimental development dependency; no production configuration or runtime performance environment is changed.

To regenerate the index, run the generator from the unmodified Chroma module directory so its imports resolve to that version:

```sh
go run /absolute/path/to/experimental/lexer-index/generate.go /path/to/chroma/v2@v2.24.1 > /path/to/metadata_index.go
```

Qualification used Go 1.25.1 for baseline and prototype. Full upstream module tests, root/lexers race checks, all 275 config comparisons, a full Caddy build and VPN runtime tests passed. Startup tracing reduced lexer-package initial allocated bytes from 2,636,848 to 532,136. Allocation volume and constructor microbenchmarks are not whole-runtime VPN performance evidence. Dedicated whole-resource and real Caddy Markdown results are recorded in [VPN_LEXER_INDEX.md](../../docs/VPN_LEXER_INDEX.md).

No full-image/current-toolchain, production/nginx, HTTP throughput or capacity qualification follows from the module tests. This remains research until the full resource and latency requirements pass.
