"""Private build overlay for Go 1.27.2, linux/amd64. The SDK stays read-only."""
import hashlib, json, subprocess, sys
from pathlib import Path
base, out = map(lambda x:Path(x).resolve(),sys.argv[1:3])
def env(key):
    return subprocess.check_output(['go','env',key],encoding='utf-8').strip()
if sys.flags.optimize or [env(k) for k in ['GOVERSION','GOOS','GOARCH']]!=['go1.27.2','linux','amd64']:
    raise SystemExit('use Python without -O and target Go 1.27.2 linux/amd64')
rt=Path(env('GOROOT'))/'src/runtime'
src=rt/'mspanset.go'
assert hashlib.sha256(src.read_bytes()).hexdigest()=='85faad45efe16dc88c72253e6279f58e2cb161d948534dda5c47672243ad367a'
out.mkdir()
text=src.read_text()
# These allocations recur across size classes. Keep the existing growth,
# indexing, locking and recycling code. Each class can still grow as needed.
for old,new in [
    ('spanSetBlockEntries = 512 // 4KB on 64-bit','spanSetBlockEntries = 64 // 512 bytes of pointers on 64-bit'),
    ('spanSetInitSpineCap = 256 // Enough for 1GB heap on 64-bit','spanSetInitSpineCap = 16 // Initially 1024 spans per set, grow on demand')]:
    assert text.count(old)==1
    text=text.replace(old,new)
patched=out/src.name
patched.write_bytes(text.encode())
subprocess.run(['gofmt','-w',patched],check=True)
for name in ['overlay','test']:
    o=json.loads((base/(name+'.json')).read_text())
    assert str(src) not in o['Replace']
    o['Replace'][str(src)]=str(patched)
    (out/(name+'.json')).write_text(json.dumps(o,indent=2))

