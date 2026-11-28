"""Prepare experimental paired Go runtime/linker overlays; default build unchanged."""
from pathlib import Path
import argparse,hashlib,json,re
def apply(raw,patch):
 lines=raw.decode().splitlines(True);out=[];cursor=0;chunks=patch.splitlines(True);i=2
 while i<len(chunks):
  m=re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@",chunks[i]);assert m, chunks[i]
  start,count=int(m[1]),int(m[2] or 1);position=start if count==0 else start-1;assert position>=cursor;out.extend(lines[cursor:position]);cursor=position;i+=1;removed=0
  while i<len(chunks) and not chunks[i].startswith("@@"):
   line=chunks[i];assert line[:1] in ("+","-")
   if line.startswith("-"):assert lines[cursor]==line[1:];cursor+=1;removed+=1
   else:out.append(line[1:])
   i+=1
  assert removed==count
 out.extend(lines[cursor:]);return "".join(out).encode()
a=argparse.ArgumentParser();a.add_argument("sdk",type=Path);a.add_argument("output",type=Path);a.add_argument("--cached-itab",action="store_true");args=a.parse_args();here=Path(__file__).resolve().parent;sdk=args.sdk.resolve();out=args.output.resolve()
expected=json.loads((here/"original_sha256.json").read_text());original={n:(sdk/"src"/n).read_bytes() for n in expected}
assert all(hashlib.sha256(original[n]).hexdigest()==h for n,h in expected.items()), "requires pinned Go 1.27.2 source"
assert not out.exists();out.mkdir(parents=True);runtime={};linker={};fixtures={}
names={"runtime/type.go":"runtime-type.go","runtime/symtab.go":"runtime-symtab.go","cmd/link/internal/ld/data.go":"link-data.go","cmd/link/internal/ld/symtab.go":"link-symtab.go","cmd/link/internal/ld/lib.go":"link-lib.go"}
for name,target in names.items():
 dest=out/target;dest.write_bytes(apply(original[name],(here/(target+".patch")).read_text(encoding="utf-8")));(runtime if name.startswith("runtime/") else linker)[str(sdk/"src"/name)]=str(dest)
for name in ("index_export_test.go","index_test.go"):
 dest=out/name;dest.write_bytes((here/name).read_bytes());fixtures[str(sdk/"src/runtime"/name)]=str(dest)
for name in ("bedolaga_text_order.go","bedolaga_text_order_test.go"):
 dest=out/name;dest.write_bytes((here.parent/"startup-layout"/name).read_bytes());linker[str(sdk/"src/cmd/link/internal/ld"/name)]=str(dest)
if args.cached_itab:
 cache=here.parent/"runtime-itab-cache";raw=(sdk/"src/runtime/iface.go").read_bytes();assert hashlib.sha256(raw).hexdigest()=="9c8005e792d0363d3b027975af8f07f2ea2f8d591fccfcb1cd117b29d3e2c8b3"
 dest=out/"iface.go";dest.write_bytes(apply(raw,(cache/"iface.patch").read_text()));runtime[str(sdk/"src/runtime/iface.go")]=str(dest)
 for name in ("itab_hash_export_r75_test.go","itab_hash_r75_test.go"):
  dest=out/name;dest.write_bytes((cache/name).read_bytes());fixtures[str(sdk/"src/runtime"/name)]=str(dest)
for name,replace in (("runtime-overlay.json",runtime),("test-overlay.json",{**runtime,**fixtures}),("linker-overlay.json",linker)):(out/name).write_text(json.dumps({"Replace":replace},indent=2))
assert all((sdk/"src"/n).read_bytes()==raw for n,raw in original.items());print(out)
