# Replacer storage experiment

This is an opt-in source overlay, not the default product. It preserves global,
file and static provider order, uses an owner-pointer provider instead of a bound
method closure, and leaves capacity for one additional provider at construction.
Filtered views continue sharing the original static store. There are no user
configuration, locking, public API or placeholder changes.

Run `python experimental/replacer-storage/prepare.py OUTPUT_DIRECTORY` from the
repository root. This checks the exact baseline source and writes an overlay
without editing it. Use the generated `overlay.json` with Go's `-overlay` flag in
the actual main module, `cmd/bedolaga-caddy`. The overlay also adds the test fixture.

Qualification used pinned Go 1.27.2 and the actual main module's local replacements.
Both reference and prototype passed existing Replacer tests plus ownership,
provider precedence, filtered-view, shared Set/Delete and concurrent-store cases,
with and without `-race`. All six test/benchmark steps completed. Race builds
enabled CGO; this does not establish complete Caddy race or platform coverage.

The construction-plus-one-provider benchmark reported 280 B/6 allocations for the
reference and 184 B/4 allocations for the prototype, each in three repeats.
Elapsed microbenchmark times on the shared build host are not performance evidence.
These results do not establish HTTP CPU, RSS, p99, VPN throughput or capacity gains.
The complete-image HTTP comparison is now finished; this overlay is not selected
for the default build. All 72 windows and three calibrations are retained in the
[comparison report](../../docs/HTTP_REPLACER_STORAGE_COMPARISON.md). Against the
previous image, joint CPU/RSS and both latency gates pass only one of nine reverse
proxy pairs and zero of nine static pairs. No whole VPN qualification is claimed.

An earlier isolated test fixture failed to compile because it omitted the actual
Caddy logger. That failure is retained; the successful rerun used the real module,
without logger substitutes. Source formatting was reproduced independently using
the pinned SDK formatter; original main-module source remained unchanged.

Functional evidence archive SHA-256:
`b94f80aa099b17d97a1a124cfae6017a8c96bde7719f86f898cda34a031b3e3d`.
Functional qualification and reduced micro-allocations did not establish a
repeatable HTTP performance improvement. Keep this experiment separate while
investigating changes with a larger measured effect.
