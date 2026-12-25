"""Create a private linker overlay for the cgo Linux/amd64 SE experiment."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("out", type=Path)
out = parser.parse_args().out.resolve()
here = Path(__file__).resolve().parent
sdk = Path(subprocess.check_output(["go", "env", "GOROOT"], text=True).strip())
if (sdk / "VERSION").read_text().splitlines()[0] != "go1.27.2":
    raise RuntimeError("expected Go 1.27.2")
ld = sdk / "src/cmd/link/internal/ld"
source = (ld / "lib.go").read_bytes()
sha = hashlib.sha256(source).hexdigest()
if sha != "8a7db5edeb42ef7bcf7c19609e76ea552d14b214093c5616073e7517063c5667":
    raise RuntimeError("review linker source before enabling the SE layout")
marker = b"\tctxt.Textp = ctxt.loader.AssignTextSymbolOrder(ctxt.Library, intlibs, ctxt.Textp)\n"
if source.count(marker) != 1:
    raise RuntimeError("unknown text assignment")
insert = b"""	if ctxt.Arch.Family == sys.AMD64 && ctxt.HeadType == objabi.Hlinux &&
		ctxt.LinkMode == LinkExternal && ctxt.BuildMode == BuildModeExe && *FlagW {
		ctxt.Textp = bedolagaOrderText(ctxt.loader, ctxt.Textp)
	}
"""
out.mkdir(parents=True, exist_ok=False)
(out / "lib.go").write_bytes(source.replace(marker, marker + insert))
mapping = {str(ld / "lib.go"): str(out / "lib.go")}
for name in ("bedolaga_text_order.go", "bedolaga_text_order_test.go"):
    mapping[str(ld / name)] = str(here / name)
(out / "overlay.json").write_text(json.dumps({"Replace": mapping}, indent=2), encoding="utf8")
(out / "manifest.json").write_text(json.dumps({
    "lib.go": sha, "target": "external exe linux/amd64 -w",
    "overlay": {Path(k).name: hashlib.sha256(Path(v).read_bytes()).hexdigest()
                for k, v in mapping.items()},
}, indent=2), encoding="utf8")
