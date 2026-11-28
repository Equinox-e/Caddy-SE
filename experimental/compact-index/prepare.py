#!/usr/bin/env python3
"""Prepare a separate Chroma 2.24.1 source tree with compact JSON lexer metadata."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("upstream", type=Path, help="unmodified Chroma v2.24.1 module directory")
    parser.add_argument("output", type=Path, help="new, nonexistent output directory")
    args = parser.parse_args()
    upstream = args.upstream.resolve(strict=True)
    output = args.output.resolve()
    if output.exists() or output.is_relative_to(upstream):
        parser.error("output must be nonexistent and outside the upstream tree")
    here = Path(__file__).resolve().parent
    manifest = json.loads((here / "manifest.json").read_text(encoding="utf-8"))
    if any(p.is_symlink() for p in upstream.rglob("*")):
        parser.error("upstream tree must not contain symbolic links")
    for name, expected in manifest["upstream_inputs_sha256"].items():
        if hashlib.sha256((upstream / name).read_bytes()).hexdigest() != expected:
            parser.error(f"upstream input differs: {name}")
    for name, expected in manifest["overlay_sha256"].items():
        if hashlib.sha256((here / "overlay" / name).read_bytes()).hexdigest() != expected:
            parser.error(f"overlay differs: {name}")
    shutil.copytree(upstream, output)
    for name in manifest["overlay_sha256"]:
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.chmod(0o644)
        target.write_bytes((here / "overlay" / name).read_bytes())
    print(f"Prepared experimental Chroma source: {output}")


if __name__ == "__main__":
    main()
