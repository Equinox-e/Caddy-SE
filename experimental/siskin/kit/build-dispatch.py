"""Produce the integrated dispatch build after building the baseline."""
from pathlib import Path
import json,os,sys,hashlib,subprocess as sp
kit=Path(__file__).parent.resolve()
repo,out,lib=[Path(p).resolve() for p in sys.argv[1:]]
assert __debug__
def sha(f):
 with f.open('rb') as s:return hashlib.file_digest(s,'sha256').hexdigest()
def run(*a):sp.run(a,check=True)
assert sha(lib)=='57a16d70248bb4993c7caf82f0ef8904e675a210c2a4e47bd3490b1027295b21'
cmd=repo/'cmd/bedolaga-caddy'
deps=cmd/'.se-assets-b0112d1f'
assert (deps/'late.mod').is_file() and sha(deps/'libaolab57a16d70248bb4.a')==sha(lib)
assert (out/'leaf/overlay.json').is_file()
os.environ.update(CGO_ENABLED='1', GOAMD64='v1',CGO_CFLAGS='-DSE_XHTTP_LIB_'+sha(lib),GOWORK='off')
os.chdir(cmd)
tags='nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp,se_ready,se_nonblocking'
name=sys.argv[4] if len(sys.argv)>4 else 'pump'
assert name in ('park','pump')
dst=out/name
assert not dst.exists()
run(sys.executable,kit/(name+'.py'),out/'leaf',dst)
flags=['-trimpath','-tags',tags,'-modfile=./.se-assets-b0112d1f/late.mod']
binary=dst/'caddy-se'
run('go','build',*flags,'-overlay='+str(dst/'overlay.json'),'-ldflags','-s -w','-o',binary,'.')
print("SHA256",sha(binary),binary.name)
test=dst/'test.json'
if name=='pump':
 # The analysis tool reads raw cgo inputs directly. Materialize the exact
 # overlay source in a private module and leave the source checkout intact.
 run(sys.executable,kit/'local.py',repo,dst,name)
 assert sha(deps/'l4-pump/modules/l4proxy/se_batch_linux.go')==sha(dst/'se_batch_linux.go')
 flags[-1]='-modfile=./.se-assets-b0112d1f/pump.mod'
 test=dst/'test-local.json'
testflags=[*flags,'-overlay='+str(test)]
proxy='github.com/mholt/caddy-l4/modules/l4proxy'
run('go','vet',*testflags,proxy,'github.com/mholt/caddy-l4/layer4','.')
for extra,n in [([],'verify'),(['-race'],'detect')]:
 run('go','test','-c',*testflags,*extra,'-o',dst/n,proxy)

