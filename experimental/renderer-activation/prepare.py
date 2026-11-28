from pathlib import Path
import argparse,hashlib,json
p=argparse.ArgumentParser(description="Prepare the unpromoted in-process renderer-activation experiment")
p.add_argument("caddy_source",type=Path);p.add_argument("chroma_source",type=Path);p.add_argument("output",type=Path);args=p.parse_args()
here=Path(__file__).resolve().parent;m=json.loads((here/"manifest.json").read_text(encoding="utf-8"));out=args.output.resolve()
if out.exists():raise SystemExit("output must not exist")
def path(base,name):
 base=base.resolve();result=(base/name).resolve()
 if not result.is_relative_to(base):raise SystemExit("path escapes source root: "+name)
 return result
def checked(base,name,digest):
 data=path(base,name).read_bytes()
 if hashlib.sha256(data).hexdigest()==digest:return data
 normalized=data.replace(b"\r\n",b"\n")
 if hashlib.sha256(normalized).hexdigest()==digest:return normalized
 raise SystemExit("source hash differs: "+name)
sources=[(args.caddy_source,"source",m["reference_caddy_sha256"],m["overlay_source_sha256"]),(args.chroma_source,"chroma",m["reference_chroma_sha256"],m["overlay_chroma_sha256"])]
for base,subdir,reference,overlay in sources:
 for name,digest in reference.items():checked(base,name,digest)
 for name,digest in overlay.items():checked(here/"overlay"/subdir,name,digest)
out.mkdir(parents=True)
for base,subdir,reference,overlay in sources:
 for origin,files in [(base,reference),(here/"overlay"/subdir,overlay)]:
  for name,digest in files.items():
   target=path(out/subdir,name);target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(checked(origin,name,digest))
for name in m["normalized_module_sha256"]:
 target=path(out/"source",name)
 target.write_bytes(target.read_bytes()+b"\nreplace github.com/alecthomas/chroma/v2 => "+json.dumps((out/"chroma").as_posix()).encode()+b"\n")
for subdir,key in [("source","qualified_caddy_sha256_by_file"),("chroma","qualified_chroma_sha256_by_file")]:
 for name,digest in m[key].items():
  data=path(out/subdir,name).read_bytes()
  if subdir=="source" and name in m["normalized_module_sha256"]:
   marker=b"\nreplace github.com/alecthomas/chroma/v2 => ";assert data.count(marker)==1
   prefix,tail=data.split(marker);assert tail.endswith(b"\n") and b"\n" not in tail[:-1]
   assert json.loads(tail)==(out/"chroma").as_posix()
   data=prefix+marker+b"{CHROMA_DIR}\n";digest=m["normalized_module_sha256"][name]
  if hashlib.sha256(data).hexdigest()!=digest:raise SystemExit("prepared source differs: "+name)
print(json.dumps({"complete":True,"caddy_files":len(m["qualified_caddy_sha256_by_file"]),"chroma_files":len(m["qualified_chroma_sha256_by_file"]),"only_two_dependency_paths_normalized":True,"default_build_enabled":False}))
