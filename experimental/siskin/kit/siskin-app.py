from pathlib import Path
import hashlib,sys,subprocess as sp,json,os
root=Path(__file__).parent.resolve()
repo=Path(sys.argv[1]).resolve()
cmd=repo/'cmd/bedolaga-caddy'
go=Path(os.environ['GOROOT'])/'src'
name=sys.argv[2]
assert name.isalpha() and __debug__
out=root/name
s=(root/'finch_compare_test.go').read_text('utf-8-sig')
assert s.count('package reflect_test')==1
test=out/'finch_check_test.go'
data=sp.check_output(['gofmt'],input=s.replace('package reflect_test','package main').encode())
if not test.exists():test.write_bytes(data)
assert test.read_bytes()==data
a=json.loads((out/'overlay.json').read_text())
p=a['Replace']
assert len(set(str(k) for k in (go/'runtime/runtime1.go',go/'reflect/type.go')) & set(p))==2
for f,t in [(go/'reflect/se_index_qa.go',root/'checked_finch_index_test.go'),(cmd/'se_index_qa_test.go',test)]:
 assert not f.exists() and str(f)not in p
 p[str(f)]=str(t)
ov=out/'app-audit.json'
ov.write_text(json.dumps(a,indent=2))
def sha(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
h=(root/'siskin.sha256').read_text().strip()
assert h==sha(root/'siskin.a')
os.environ.update(GOAMD64='v2',CGO_ENABLED='1',CGO_CFLAGS='-DSE_XHTTP_LIB_'+h)
cmdline=['go','test','-c','-trimpath','-tags','nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp,se_ready,se_nonblocking,se_local_rust','-modfile=./.se-assets-b0112d1f/dawn.mod','-overlay='+str(ov),'-ldflags','-s -w']
kit=root
os.environ.update(SE_ELF_RELINK=str(kit/'zig-garnet.py'),SE_ELF_PYTHON=sys.executable)
tool=kit/'finch-link'/('link.exe' if os.name=='nt' else 'link')
wrap=repo/'experimental/startup-layout/toolexec.py'
assert tool.is_file() and wrap.is_file()
if os.name=='nt':assert sha(tool)=='433c09fa888529f459063b0c31125dbc8f71fe74625e6f958d089aca888bb2a1'
assert all('"' not in str(f)for f in [tool,wrap,sys.executable])
wrapper=' '.join('"'+str(f)+'"'for f in [sys.executable,wrap,tool])
cmdline.insert(2,'-toolexec='+wrapper)
print("SE layout linker",sha(tool),flush=True)
os.chdir(cmd)
for flags,key in [([], 'verify'),(['-race'],'detect')]:
 dest=out/('types'+key)
 sp.run([*cmdline,*flags,'-o',dest,'.'],check=True)
 print(key,sha(dest),flush=True)
