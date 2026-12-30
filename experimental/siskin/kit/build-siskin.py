"""Build the admission experiment using the prepared dispatch source tree."""
from pathlib import Path
import os,subprocess as sp,sys,hashlib
kit=Path(__file__).parent.resolve()
repo,base,out=[Path(k).resolve()for k in sys.argv[1:4]]
name=sys.argv[4]
assert __debug__ and name.isalpha() and (base/'overlay.json').exists()
def sha(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def run(*a):sp.run(a,check=True)
cmd=repo/'cmd/bedolaga-caddy'
deps=cmd/'.se-assets-b0112d1f'
h='57a16d70248bb4993c7caf82f0ef8904e675a210c2a4e47bd3490b1027295b21'
assert sha(deps/'libaolab57a16d70248bb4.a')==h
if name in ('siskin','siskinscan'):
 ar='siskin'
 h=(kit/(ar+'.sha256')).read_text('ascii').strip()
 assert sha(kit/(ar+'.a'))==h
os.environ.update(CGO_ENABLED='1', GOAMD64='v2',CGO_CFLAGS='-DSE_XHTTP_LIB_'+h,GOWORK='off')
os.chdir(cmd)
assert sp.check_output(['go','env','GOVERSION']).strip()==b'go1.27.2'
dst=out/name
if not dst.exists():
 run(sys.executable,kit/'compose-siskin.py',repo,base,out,name)
flags=['-trimpath','-tags','nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp,se_ready,se_nonblocking,se_local_rust','-modfile=./.se-assets-b0112d1f/dawn.mod']
os.environ.update(SE_ELF_RELINK=str(kit/'zig-garnet.py'),SE_ELF_PYTHON=sys.executable)
tool=kit/'finch-link'/('link.exe' if os.name=='nt' else 'link')
wrap=repo/'experimental/startup-layout/toolexec.py'
assert tool.is_file() and wrap.is_file()
if os.name=='nt':assert sha(tool)=='433c09fa888529f459063b0c31125dbc8f71fe74625e6f958d089aca888bb2a1'
assert all('"' not in str(f)for f in [tool,wrap,sys.executable])
wrapper=' '.join('"'+str(f)+'"'for f in [sys.executable,wrap,tool])
flags.insert(1,'-toolexec='+wrapper)
print("SE layout linker",sha(tool),flush=True)
binary=dst/'caddy-se'
run('go','build',*flags,'-overlay='+str(dst/'overlay.json'),'-ldflags','-s -w','-o',binary,'.')
print("SHA256",sha(binary),binary.name,flush=True)
if name.endswith('scan'):sys.exit()
if not (deps/('l4-'+name)).exists():run(sys.executable,kit/'dawn-local.py',repo,dst,name)
assert sha(deps/('l4-'+name)/'modules/l4proxy/se_batch_linux.go')==sha(dst/'se_batch_linux.go')
flags[-1]='-modfile=./.se-assets-b0112d1f/'+name+'.mod'
testflags=[*flags,'-overlay='+str(dst/'test-local.json')]
pkg='github.com/mholt/caddy-l4/modules/l4proxy'
run('go','vet',*testflags,pkg,'github.com/mholt/caddy-l4/layer4','.')
for extra,n in [([],'verify'),(['-race'],'detect')]:
 run('go','test','-c',*testflags,*extra,'-ldflags','-s -w','-o',dst/n,pkg)
 print(n,sha(dst/n),flush=True)
