"""Create the baseline x86-64 variant of the pinned Siskin engine recipe."""
from pathlib import Path
import hashlib
import json
import sys

kit = Path(sys.argv[1]).resolve(strict=True)
source = (kit / 'rust-siskin.py').read_text(encoding='utf-8-sig')
start = source.index(" if name not in ('credit','hybrid'):\n  cpus=")
end = source.index(" if name!='credit':", start)
if "target-cpu=x86-64-v2" not in source[start:end]:
    raise SystemExit("Unexpected engine recipe")
source = source[:start] + " # Default Rust x86-64 target, with no v2 override.\n" + source[end:]
tail = "  name='siskin'\n expected="
if source.count(tail) != 1:
    raise SystemExit("Unexpected engine target")
source = source.replace(tail, "  name='siskinlegacy'\n expected=")
compile(source, 'rust-v1.py', 'exec')
meta = json.loads(Path(__file__).with_name('build.json').read_text())
for name, data in [('siskinlegacy.sha256', meta['rust_linux_amd64_v1'] + '\n'),
                   ('rust-v1.py', source)]:
    path = kit / name
    raw = data.encode()
    if not path.exists():
        with path.open('xb') as f:
            f.write(raw)
    if path.read_bytes() != raw:
        raise SystemExit('A different version already exists in ' + name)
    print(hashlib.sha256(raw).hexdigest(), name)
