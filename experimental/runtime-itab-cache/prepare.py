"""Create an explicit Go overlay; never modify the SDK or enable by default."""
from pathlib import Path
import argparse,hashlib,json
a=argparse.ArgumentParser();a.add_argument("sdk",type=Path);a.add_argument("output",type=Path);a.add_argument("--test-fixtures",action="store_true");args=a.parse_args()
source=args.sdk.resolve()/"src/runtime/iface.go";raw=source.read_bytes()
assert hashlib.sha256(raw).hexdigest()=="9c8005e792d0363d3b027975af8f07f2ea2f8d591fccfcb1cd117b29d3e2c8b3", "requires pinned Go 1.27.2 runtime source"
old="\th := itabHashFunc(m.Inter, m.Type) & mask"
new="""	// Static itabs already carry the concrete type hash. Avoid touching
	// otherwise cold type metadata while populating or growing the table.
	// Dynamically created itabs have Hash zero; retain their original lookup.
	typeHash := m.Hash
	if typeHash == 0 {
		typeHash = m.Type.Hash
	}
	h := uintptr(m.Inter.Type.Hash^typeHash) & mask"""
text=raw.decode();assert text.count(old)==1;text=text.replace(old,new)
assert not args.output.exists();args.output.mkdir(parents=True);dest=args.output.resolve()/"iface.go";dest.write_text(text,encoding="utf-8",newline="\n")
replace={str(source):str(dest)}
if args.test_fixtures:
 for name in ("itab_hash_export_r75_test.go","itab_hash_r75_test.go"):
  fixture=Path(__file__).resolve().parent/name;target=args.output.resolve()/name;target.write_bytes(fixture.read_bytes());replace[str(source.parent/name)]=str(target)
(args.output/"overlay.json").write_text(json.dumps({"Replace":replace},indent=2))
print(args.output/"overlay.json")
