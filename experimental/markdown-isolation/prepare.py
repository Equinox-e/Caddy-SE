from pathlib import Path
import argparse,hashlib,json,shutil
p=argparse.ArgumentParser(description="Prepare the optional, unpromoted Markdown process-isolation experiment")
p.add_argument("source",type=Path);p.add_argument("output",type=Path);args=p.parse_args()
here=Path(__file__).resolve().parent;manifest=json.loads((here/"manifest.json").read_text(encoding="utf-8"))
source=args.source.resolve();output=args.output.resolve()
if output.exists():raise SystemExit("output must not exist")
def checked(base,name):
 path=(base/name).resolve()
 if not path.is_relative_to(base):raise SystemExit("path escapes root: "+name)
 return path
def reference_bytes(name,digest):
 data=checked(source,name).read_bytes()
 if hashlib.sha256(data).hexdigest()==digest:return data
 # Windows checkouts can use CRLF; accept only an exact qualified LF hash.
 normalized=data.replace(b"\r\n",b"\n")
 if hashlib.sha256(normalized).hexdigest()==digest:return normalized
 raise SystemExit("reference source differs: "+name)
for name,digest in manifest["reference_source_sha256"].items():
 reference_bytes(name,digest)
for name,digest in manifest["overlay_sha256"].items():
 if hashlib.sha256(checked(here/"overlay",name).read_bytes()).hexdigest()!=digest:raise SystemExit("overlay differs: "+name)
output.mkdir(parents=True)
for name,digest in manifest["reference_source_sha256"].items():
 target=checked(output,name);target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(reference_bytes(name,digest))
for name in manifest["overlay_sha256"]:
 target=checked(output,name);target.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(checked(here/"overlay",name),target)
for name,digest in manifest["all_qualified_source_sha256"].items():
 if hashlib.sha256(checked(output,name).read_bytes()).hexdigest()!=digest:raise SystemExit("prepared bytes differ: "+name)
print(json.dumps({"complete":True,"files":len(manifest["all_qualified_source_sha256"]),"default_build_enabled":False}))
