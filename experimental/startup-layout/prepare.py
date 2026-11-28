"""Prepare an isolated Go 1.27.2 linker overlay; never edit the installed SDK."""
from pathlib import Path
import argparse
import hashlib
import json
import tarfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--sdk-archive', type=Path, required=True)
p.add_argument('--output', type=Path, required=True)
p.add_argument('--overlay-root', required=True, help='Output directory as seen by the Go build container')
args = p.parse_args()
assert not args.output.exists(), 'Refuse to overwrite a previous build input'
assert hashlib.sha256(args.sdk_archive.read_bytes()).hexdigest() == 'aaf36908c6c6e01717832506336e0cec2813b521b2075afcfa8b25be2e5b9e40'
with tarfile.open(args.sdk_archive) as archive:
    assert archive.extractfile('go/VERSION').read().startswith(b'go1.27.2\n')
    original = archive.extractfile('go/src/cmd/link/internal/ld/lib.go').read()
source = original.decode('utf-8')
old = '\tctxt.Textp = ctxt.loader.AssignTextSymbolOrder(ctxt.Library, intlibs, ctxt.Textp)\n'
assert source.count(old) == 1
new = old + '''	// Experimental layout is restricted to the qualified release target.
	if ctxt.Arch.Family == sys.AMD64 && ctxt.HeadType == objabi.Hlinux &&
		ctxt.LinkMode == LinkInternal && ctxt.BuildMode == BuildModeExe && *FlagW {
		ctxt.Textp = bedolagaOrderText(ctxt.loader, ctxt.Textp)
	}
'''
args.output.mkdir(parents=True)
(args.output / 'lib.go').write_text(source.replace(old, new), encoding='utf-8', newline='\n')
here = Path(__file__).resolve().parent
for name in ('bedolaga_text_order.go', 'bedolaga_text_order_test.go'):
    data = (here / name).read_text(encoding='utf-8-sig')
    (args.output / name).write_text(data, encoding='utf-8', newline='\n')
replace = {f'/usr/local/go/src/cmd/link/internal/ld/{n}': f'{args.overlay_root.rstrip("/")}/{n}' for n in ('lib.go', 'bedolaga_text_order.go', 'bedolaga_text_order_test.go')}
(args.output / 'overlay.json').write_text(json.dumps({'Replace': replace}, indent=2), encoding='utf-8', newline='\n')
(args.output / 'manifest.json').write_text(json.dumps({'sdk': 'go1.27.2', 'original_lib_go_sha256': hashlib.sha256(original).hexdigest(), 'overlay_sha256': {n: hashlib.sha256((args.output / n).read_bytes()).hexdigest() for n in ('lib.go', 'bedolaga_text_order.go', 'bedolaga_text_order_test.go')}, 'runtime_unchanged': True, 'symbols_not_removed': True, 'performance_qualified': False}, indent=2), encoding='utf-8', newline='\n')
print('Isolated linker overlay prepared; no installed SDK or product file modified.')
