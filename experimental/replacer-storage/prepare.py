"""Prepare an exact-source experimental Go overlay without editing Caddy."""

import hashlib
import json
from pathlib import Path
import sys


def main():
    experiment = Path(__file__).resolve().parent
    repository = experiment.parents[1]
    baseline = repository / "caddy-core/replacer.go"
    expected_baseline = "4e9b7f4705f2e6fb58ac695e6b975d5d0bc1f1016a5c7f7d766b5c34172bca46"
    if hashlib.sha256(baseline.read_bytes()).hexdigest() != expected_baseline:
        raise SystemExit("Baseline source differs; requalify the overlay before use")
    sources = {
        "replacer.go": "afbb3f45500cbce828c4f69e36ed35d30c85e1747b5d6f24ac9046c6a8eb9fc8",
        "replacer_providers_r66_test.go": "2eb245a6c16708fb7e173464008bfb59ed5a39d7ee95fc4fbed2e627665cd924",
    }
    for name, digest in sources.items():
        if hashlib.sha256((experiment / name).read_bytes()).hexdigest() != digest:
            raise SystemExit(f"Experimental input changed: {name}; requalification required")
    if len(sys.argv) != 2:
        raise SystemExit("Usage: prepare.py OUTPUT_DIRECTORY (must not exist)")
    output = Path(sys.argv[1]).resolve()
    output.mkdir(parents=True, exist_ok=False)
    replacements = {}
    for name in sources:
        target = output / name
        target.write_bytes((experiment / name).read_bytes())
        replacements[str(repository / "caddy-core" / name)] = str(target)
    (output / "overlay.json").write_text(
        json.dumps({"Replace": replacements}, indent=2) + "\n", encoding="utf-8"
    )
    (output / "inputs.json").write_text(
        json.dumps({"baseline_sha256": expected_baseline, "overlay_sha256": sources}, indent=2)
        + "\n",
        encoding="utf-8",
    )
    print(output / "overlay.json")


if __name__ == "__main__":
    main()
