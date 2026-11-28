# Deferred Chroma style loading — research prototype

This experiment preserves all 74 embedded Chroma 2.24.1 styles and defers their XML decoding until a style's entries are first used. It targets startup work in the Go HTTP/admin frontend, which imports template and syntax-highlighting support even when VPN traffic does not use it. The root product build does not enable this overlay.

The public registry still contains named `*Style` values. Reading a name, listing the registry or creating an inherited builder does not load entries. Entry lookup, type enumeration and XML marshaling resolve the immutable style through `sync.OnceValue`. Value copies share initialization; concurrent readers load once; loader panics are replayed. Changing a copied style's public name and unmarshaling new XML retain their ordinary behavior. A checked generated index contains the names from the unchanged XML assets.

`overlay/` contains five source/test files; `manifest.json` pins the upstream inputs and overlay bytes. Chroma's MIT license is preserved in `COPYING.Chroma` and in every prepared module's original `COPYING`. All lexer definitions, style XML files and other module code remain unchanged. No dependency sources are downloaded or changed by the preparation script.

With Python 3.9 or newer and an already available, unmodified Chroma module:

```sh
python3 experimental/lazy-styles/prepare.py /path/to/chroma/v2@v2.24.1 /path/to/new/chroma-lazy
cd /path/to/new/chroma-lazy
go test -p 1 ./...
CGO_ENABLED=1 go test -race -p 1 . ./styles
```

Use a separate Caddy source checkout to add a local `replace github.com/alecthomas/chroma/v2 => /path/to/new/chroma-lazy` to the main build module; add the same replacement to the core module when testing that module independently. This is a development dependency selection, not a production configuration or runtime tuning instruction.

The qualified prototype passed the complete upstream Chroma package suite, race tests for the root/styles packages, canonical XML and entry/inheritance comparisons for every embedded style, a complete Caddy build and VPN runtime tests. Qualification used Go 1.25.1 for both baseline and prototype. Initialization tracing reduced style-package initial allocated bytes from 1,994,840 to 19,992; this is allocation volume, not measured resident-memory savings. The dedicated HTTP/admin-enabled VPN comparison and real Caddy Markdown checks are reported in [VPN_LAZY_STYLES.md](../../docs/VPN_LAZY_STYLES.md).

First use pays the deferred XML parse cost. The prototype needs measured whole-runtime CPU/RSS, cold and warm HTTP behavior and current-toolchain/full-image qualification before integration. It does not establish the full VPN performance goal or superiority over nginx.
