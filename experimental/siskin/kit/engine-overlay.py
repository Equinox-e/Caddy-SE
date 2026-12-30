"""Compose the layer4 experiment on the verified single-process overlay."""
import hashlib,json,subprocess,sys
from pathlib import Path
src,ref,out=map(lambda p:Path(p).resolve(),sys.argv[1:4])
here=Path(__file__).resolve().parent
assert __debug__
out.mkdir()
def install(path,text):
 f=out/path.name
 assert not f.exists()
 f.write_bytes(text.encode())
 subprocess.run(['gofmt','-w',f],check=True)
 changes[str(path)]=str(f)
def edit(path,edits,tail=''):
 p=src/path
 before=Path(o['Replace'].get(str(p),p))
 text=before.read_text(encoding="utf-8")
 for a,b in edits:
  assert text.count(a)==1,(p,a,text.count(a))
  text=text.replace(a,b)
 install(p,text+tail)
o=json.loads((ref/'overlay.json').read_text())
changes={}
edit('caddy-l4/layer4/connection.go',[],'''
// SEUnixPrefix is borrowed synchronously after SECanDelegate. Callers must
// send or copy it before the top-level terminal handler returns.
func (cx *Connection) SEUnixPrefix() []byte {
 if !cx.SECanDelegate() { return nil }
 return cx.buf[cx.offset:]
}
''')
edit('caddy-l4/modules/l4proxy/proxy.go',[
 ('streams         *streamLoop','streams         *streamLoop\n batch *seBatch'),
 ('\treturn nil\n}\n\n// Handle handles the downstream connection.', '\th.prepareBatch()\n\treturn nil\n}\n\n// Handle handles the downstream connection.'),
 ('// establish all upstream connections','''if h.batch!=nil {
    if settled,e:=h.batch.try(down,upstream);settled{return e}
  }
  // establish all upstream connections'''),
 ('func (h *Handler) Cleanup() error {','func (h *Handler) Cleanup() error {\n if h.batch!=nil{h.batch.drain()}')
])
prod=src/'caddy-l4/modules/l4proxy'
install(prod/'se_batch_linux.go',(here/'engine-batch.go').read_text(encoding="utf-8"))
install(prod/'se_batch_other.go','''//go:build !linux || !amd64 || !se_ready || !se_nonblocking
package l4proxy
import "github.com/mholt/caddy-l4/layer4"
type seBatch struct{}
func(*Handler)prepareBatch(){}
func (*seBatch) drain(){}
func (*seBatch)try(*layer4.Connection,*Upstream)(bool,error){return false,nil}
''')
for kind in ['overlay','test']:
 u=json.loads((ref/(kind+'.json')).read_text())
 u['Replace'].update(changes)
 if kind=='test':
  u['Replace'][str(prod/'se_batch_linux_test.go')]=str(here/'engine-batch_test.go')
 (out/(kind+'.json')).write_text(json.dumps(u,indent=2))

