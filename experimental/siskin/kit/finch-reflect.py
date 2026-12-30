from pathlib import Path
import sys,os,hashlib,subprocess as sp
kit=Path(__file__).parent.resolve()
repo=Path(sys.argv[1]).resolve()
assert __debug__
def sha(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
dest=sys.argv[2] if len(sys.argv)>2 else 'finch'
assert dest.isalpha()
flags=['test','-c','-trimpath','-overlay='+str(kit/'finch-tests.json'),'-ldflags','-s -w']
tool=kit/'finch-link'/('link.exe' if os.name=='nt' else 'link')
wrap=repo/'experimental/startup-layout/toolexec.py'
assert tool.is_file() and wrap.is_file()
if os.name=='nt':assert sha(tool)=='433c09fa888529f459063b0c31125dbc8f71fe74625e6f958d089aca888bb2a1'
assert all('"' not in str(f)for f in [tool,wrap,sys.executable])
wrapper=' '.join('"'+str(f)+'"'for f in [sys.executable,wrap,tool])
flags.insert(2,'-toolexec='+wrapper)
print("SE layout linker",sha(tool),flush=True)

os.environ.update(GOAMD64='v2',CGO_ENABLED='1')
os.chdir(repo/'experimental/startup-layout')
for extra,kind in [([], 'verify'),(['-race'],'detect')]:
 destfile=kit/(dest+"reflect"+kind)
 sp.run(['go',*flags,*extra,'-o',destfile,'reflect'],check=True)
 print(destfile.name,sha(destfile))
