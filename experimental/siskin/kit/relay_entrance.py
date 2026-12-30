"""Lay out a PROXY v2 preamble on a bounded local buffer."""
from pathlib import Path
import hashlib,sys,subprocess as sp
def fixed(path):
 assert __debug__ and hashlib.sha256(path.read_bytes()).hexdigest()=='4540a137d3e5380e020d75bffbf2f5628471a3d11080e44e4256c5a073fdcd6d'
 s=path.read_text('utf8')
 def once(a,b):
  nonlocal s
  assert s.count(a)==1,a
  s=s.replace(a,b)
 once('import (\n\t"io"','import (\n\t"encoding/binary"\n\t"io"')
 once('Keep the existing selector and the same PROXY header encoder.', 'Keep the existing selector and the same PROXY address semantics.')
 once('type seBatch struct {','type seBatch struct {\n    compactHeader bool')
 once('b := &seBatch{ep: ep,','b := &seBatch{compactHeader: os.Getenv("CADDY_SE_EXPERIMENT_COMPACT_PP2")=="1", ep: ep,')
 start='func (b *seBatch) try('
 once(start,Path(__file__).with_name('relay_header.go.in').read_text('utf-8-sig')+'\n'+start)
 i=s.index('h := proxyproto.HeaderProxyFromAddrs(2, c.RemoteAddr(), c.LocalAddr())')
 j=s.index('used, e := b.open(',i)
 s=s[:i]+'''var header [52]byte
    src,dst:=c.RemoteAddr(),c.LocalAddr()
    var hdr []byte
    if b.compactHeader{hdr=seTCPHeader(&header,src,dst)}
    if hdr==nil{
        h:=proxyproto.HeaderProxyFromAddrs(2,src,dst)
        if h==nil{return false,nil}
        h.Command=proxyproto.PROXY
        encoded,err:=h.Format()
        if err!=nil{return false,nil}
        hdr=encoded
    }
    '''+s[j:]
 path.write_bytes(sp.check_output(['gofmt'],input=s.encode()))
if __name__=='__main__':fixed(Path(sys.argv[1]))
