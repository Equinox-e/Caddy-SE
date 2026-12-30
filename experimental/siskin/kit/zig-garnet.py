"""Cross-build adapter for Zig 0.14.1. Repeat its full link exactly before ordering any sections."""
from pathlib import Path
import sys,os,subprocess as sp,hashlib,tempfile
assert __debug__ and sys.platform=='win32'
driver=sys.argv[1:]
assert Path(driver[0]).name=='zig.exe' and driver[1]=='cc'
assert sp.check_output([driver[0],'version']).strip()==b'0.14.1'
order=Path(__file__).parent/'native-mix.list'
assert hashlib.sha256(order.read_bytes()).hexdigest()=='5b7706faf2845ee8923774046860390d6a711d458defd1a093f8b01bfac256f3'
job=sp.run(driver+['-v'],capture_output=True,check=True)
lines=job.stderr.decode('utf8').splitlines()
q,=[ln for ln in lines if ln.startswith('ld.lld ')]
# Zig prints -L directories verbatim even if they contain spaces.
# Quote them with a sentinel during splitting. No platform shell.
assert '\x1d' not in q and '"'not in q
for d in sorted({s[2:] for s in driver if s.startswith('-L') and ' ' in s},key=len,reverse=True):
 q=q.replace(d,d.replace(' ','\x1d'))
args=[t.replace('\x1d',' ')for t in q.split(' ')]
assert 'elf_x86_64'in args and '-s'in args and args.count('-o')==driver.count('-o')==1
oi=args.index('-o')+1
output=Path(args[oi])
assert output.is_file()and not output.is_symlink() and output==Path(driver[driver.index('-o')+1])
assert all(z and not z.startswith('@')for z in args)
for arg in args:
 if arg.endswith(('.o','.a')):assert Path(arg).is_file()
def run(path,extras=(),strip=True):
 params=args.copy()
 params[oi]=str(path)
 if not strip:params.remove('-s')
 sp.run([driver[0],*params,*extras],check=True)
def digest(path):
 with path.open('rb') as f:return hashlib.file_digest(f,'sha256').digest()
with tempfile.TemporaryDirectory(dir=output.parent)as tmp:
 out=Path(tmp)/'staged.elf'
 run(out)
 assert digest(out)==digest(output)
 extra=['--symbol-ordering-file='+str(order),'--no-warn-symbol-ordering']
 run(out,extra)
 assert digest(out)!=digest(output)
 os.replace(out,output)
