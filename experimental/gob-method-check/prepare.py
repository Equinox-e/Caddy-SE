"""Create a pinned encoding/gob overlay without editing the SDK."""
from pathlib import Path
import argparse,hashlib,json
a=argparse.ArgumentParser();a.add_argument("sdk",type=Path);a.add_argument("output",type=Path);a.add_argument("--test-fixtures",action="store_true");args=a.parse_args()
source=args.sdk.resolve()/"src/encoding/gob/type.go";raw=source.read_bytes()
assert hashlib.sha256(raw).hexdigest()=="23a310e5cf77233c32878c5898eb883147f8b894a97c6c82f7a4e5fbf61bed06", "requires pinned Go 1.27.2 source"
old='\tif typ.Kind() != reflect.Pointer {\n\t\t// Not a pointer, but does the pointer work?'
new='\tif typ.Kind() != reflect.Pointer {\n\t\t// Unnamed non-struct types and predeclared types cannot acquire\n\t\t// pointer receiver methods. Unnamed structs may promote methods\n\t\t// from embedded fields, so they must retain the pointer check.\n\t\tif typ.PkgPath() == "" && typ.Kind() != reflect.Struct {\n\t\t\treturn false, 0\n\t\t}\n\t\t// Not a pointer, but does the pointer work?'
text=raw.decode();assert text.count(old)==1;text=text.replace(old,new)
assert not args.output.exists();args.output.mkdir(parents=True);dest=args.output.resolve()/"type.go";dest.write_text(text,encoding="utf-8",newline="\n")
replace={str(source):str(dest)}
if args.test_fixtures:
 target=args.output.resolve()/"fixture_test.go";target.write_bytes((Path(__file__).resolve().parent/"fixture_test.go").read_bytes());replace[str(source.parent/"r77_fixture_test.go")]=str(target)
(args.output/"overlay.json").write_text(json.dumps({"Replace":replace},indent=2));print(args.output/"overlay.json")
