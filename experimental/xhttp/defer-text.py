"""Defer private text-processing tables for Caddy SE's unified build.

Run from cmd/bedolaga-caddy after defer-markdown.py, using the same private
directory. Never modify the Go module cache. A Go version or dependency
upgrade must retain the upstream package tests and the SE first-use tests.
"""
from pathlib import Path
import json
import re
import shutil
import subprocess
import sys


def copy_module(module, version, name):
    info = json.loads(subprocess.check_output(["go", "list", "-m", "-json", module]))
    if (info["Path"] != module or info["Version"] != version
            or info.get("Replace") or not info.get("Sum")):
        raise RuntimeError(f"review dependency {module} before deferring its tables")
    dest = work / name
    shutil.copytree(info["Dir"], dest, copy_function=shutil.copyfile)
    try:
        location = "./" + dest.relative_to(Path.cwd().resolve()).as_posix()
    except ValueError:
        location = dest.as_posix()
    replacements.append(f'replace {module} => {json.dumps(location, ensure_ascii=False)}\n')
    return dest


def change(path, old, new):
    source = path.read_text(encoding="utf-8")
    if source.count(old) != 1:
        raise RuntimeError(f"unexpected source in {path} for {old!r}")
    path.write_bytes(source.replace(old, new).encode())


def defer_patterns(package, expected, reads):
    # All selected variables are package-private and used in their defining
    # file. The pinned sources use only method calls and parser arguments.
    # Preserve expression evaluation order and pass the original compiler.
    declaration = re.compile(r"^(?:var |\t)([a-z]\w*)[ \t]+= regexp\.MustCompile\(", re.M)
    patterns, uses = 0, 0
    for path in sorted(package.glob("*.go")):
        if path.name.endswith("_test.go"):
            continue
        source = path.read_text(encoding="utf-8")
        names = declaration.findall(source)
        if not names:
            continue
        for name in names:
            matches = re.compile(r"\b" + name + r"(?=\.|,)")
            source, hits = matches.subn(name + "()", source)
            if not hits:
                raise RuntimeError(f"missing read of {name} in {path}")
            uses += hits
            # Semver assigns its package variables inside init.
            source = source.replace("var " + name + " *regexp.Regexp\n",
                                    "var " + name + " func() *regexp.Regexp\n")
        source = declaration.sub(lambda m: m[0].replace("regexp.MustCompile(",
                                                       "seCompileText(regexp.MustCompile, "), source)
        path.write_bytes(source.encode())
        patterns += len(names)
    if (patterns, uses) != (expected, reads):
        raise RuntimeError(f"review {package}: found {patterns} patterns and {uses} reads")
    pkg = package.name
    (package / "se_lazy_text.go").write_text(f"""//go:build go1.21

package {pkg}

import (
    "regexp"
    "sync"
)

func seCompileText(compile func(string) *regexp.Regexp, expr string) func() *regexp.Regexp {{
    return sync.OnceValue(func() *regexp.Regexp {{ return compile(expr) }})
}}
""", encoding="utf-8")


work = Path(sys.argv[1]).resolve()
mod = work / "assets.mod"
replacements = []
if not mod.is_file() or not (work / "overlay.json").is_file():
    raise RuntimeError("run defer-markdown.py first")
gold = copy_module("github.com/yuin/goldmark", "v1.8.2", "goldmark")
black = copy_module("github.com/russross/blackfriday/v2", "v2.1.0", "blackfriday")
step = copy_module("github.com/smallstep/cli-utils", "v0.12.2", "cli-utils")
semver = copy_module("github.com/Masterminds/semver/v3", "v3.4.0", "semver")
defer_patterns(gold / "extension", 7, 7)
defer_patterns(gold / "parser", 10, 11)
defer_patterns(gold / "util", 1, 1)
defer_patterns(black, 5, 5)
defer_patterns(step / "usage", 5, 6)
defer_patterns(step / "pkg/blackfriday", 5, 5)
defer_patterns(semver, 6, 7)

# Keep the generators and lookup behavior intact. Use independent once
# functions so a text-only request need not populate unrelated tables.
case = gold / "util/unicode_case_folding.go"
change(case, "package util\n", 'package util\n\nimport "sync"\n')
change(case, "var unicodeCaseFoldings map[rune][]rune\n\nfunc init() {\n\tunicodeCaseFoldings =",
       "var unicodeCaseFoldings = sync.OnceValue(func() map[rune][]rune {\n\tunicodeCaseFoldings :=")
change(case, "\n}\n", "\n\treturn unicodeCaseFoldings\n})\n")
change(gold / "util/util.go", "unicodeCaseFoldings[r]", "unicodeCaseFoldings()[r]")
entities = black / "entities.go"
change(entities, "package blackfriday\n", '//go:build go1.21\n\npackage blackfriday\n\nimport "sync"\n')
change(entities, "var entities = map[string]bool{",
       "var entities = sync.OnceValue(func() map[string]bool {\n\treturn map[string]bool{")
change(entities, "\n}\n", "\n\t}\n})\n")
change(black / "esc.go", "entities[string(s[end:endEntityPos+1])]",
       "entities()[string(s[end:endEntityPos+1])]")
mod.write_bytes(mod.read_bytes() + "".join(replacements).encode())
