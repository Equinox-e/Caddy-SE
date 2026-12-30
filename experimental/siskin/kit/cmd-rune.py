from pathlib import Path
import hashlib,sys,subprocess as sp,json,os
root=Path(__file__).parent.resolve()
repo=Path(sys.argv[1]).resolve()
cmd=repo/'cmd/bedolaga-caddy'
go=Path(os.environ['GOROOT'])/'src'
name=sys.argv[2]
assert name.isalpha() and __debug__
out=root/name
a=json.loads((out/'overlay.json').read_text())
p=a['Replace']
assert str(repo/'caddy-core/cmd/se_command.go') in p
for f,t in [(repo/'caddy-core/cmd/se_command_test.go',root/'se_command_test.go')]:
 assert not f.exists() and str(f)not in p
 p[str(f)]=str(t)
ov=out/'audit.json'
ov.write_text(json.dumps(a,indent=2))
def sha(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
h=(root/'brook.sha256').read_text().strip()
assert h==sha(root/'brook.a')
os.environ.update(GOAMD64='v2',CGO_ENABLED='1',CGO_CFLAGS='-DSE_XHTTP_LIB_'+h)
cmdline=['go','test','-c','-trimpath','-tags','nobadger,nomysql,nopgx,netgo,osusergo,se_xhttp,se_ready,se_nonblocking,se_local_rust','-modfile=./.se-assets-b0112d1f/dawn.mod','-overlay='+str(ov),'-ldflags','-s -w']
kit=root
os.environ.update(SE_ELF_RELINK=str(kit/'zig-garnet.py'),SE_ELF_PYTHON=sys.executable)
tool=kit/'rune-link'/('link.exe' if os.name=='nt' else 'link')
wrap=repo/'experimental/startup-layout/toolexec.py'
assert tool.is_file() and wrap.is_file()
if os.name=='nt':assert sha(tool)=='a0831e2668c112a2d24b1dbfc04e0a6194e7b51015ffa640f1702f508bda65c2'
assert all('"' not in str(f)for f in [tool,wrap,sys.executable])
wrapper=' '.join('"'+str(f)+'"'for f in [sys.executable,wrap,tool])
cmdline.insert(2,'-toolexec='+wrapper)
print("SE layout linker",sha(tool),flush=True)
os.chdir(cmd)
for flags,key in [([], 'verify'),(['-race'],'detect')]:
 dest=out/('boot'+key)
 sp.run([*cmdline,*flags,'-o',dest,'github.com/caddyserver/caddy/v2/cmd'],check=True)
 print(key,sha(dest),flush=True)
