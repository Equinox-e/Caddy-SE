from pathlib import Path
import hashlib,sys,subprocess as sp
def patch(src,dst,default='32'):
 assert default in ('32','64','144')
 raw=src.read_bytes()
 assert hashlib.sha256(raw).hexdigest()=='d826b9b0de6231316c33a7750821fbebfe1c5daddb78d99927fdbdbb671a6425'
 code=raw.decode()
 def once(a,b):
  nonlocal code
  assert code.count(a)==1,(a,code.count(a))
  code=code.replace(a,b)
 once('unsigned char *buf, size_t length) {','unsigned char *buf, size_t length, size_t normal) {')
 once('do { k=recv(src,buf,length,MSG_DONTWAIT); }','''// Grow only the ready client-to-Unix read. No low-water mark,
            // timer, extra poll or second read on an empty socket.
            size_t limit = key&1 ? normal : length;
            do { k=recv(src,buf,limit,MSG_DONTWAIT); }''')
 once('\t"net"\n','\t"net"\n\t"os"\n')
 once('func (b *seBatch) run() {','''// One scratch buffer belongs to this loop. No per-connection allocation
// on successful full sends. A blocked flow may own one extra tail, at
// which point all other sockets return to the original bound.
const seRelayNormal = len(relayBlock{})

func seBurstLimit(setting string) int {
 if setting=="" { setting="'''+default+'''" }
 switch setting {
 case "64":return max(seRelayNormal,64<<10)
 case "144":return max(seRelayNormal,144<<10)
 default:return seRelayNormal
 }
}
type seBurstBudget struct {
 limit int
 owner *seFlow
}
func (g *seBurstBudget) readSize() int {
 if g.owner!=nil{return seRelayNormal}
 return g.limit
}
func (g *seBurstBudget) release(f *seFlow, remove bool) {
 if g.owner==f && (remove || f.pending[0]==nil) {g.owner=nil}
}
func (g *seBurstBudget) keep(f *seFlow, side int, rest []byte) error {
 if len(rest)>seRelayNormal {
  if side!=0 || len(rest)>g.limit || g.owner!=nil {return io.ErrShortWrite}
  g.owner=f
 }
 f.pending[side]=append([]byte(nil),rest...)
 return nil
}
func (b *seBatch) run() {''')
 once('var block *relayBlock','''var block []byte
 guard:=seBurstBudget{limit:seBurstLimit(os.Getenv("CADDY_SE_EXPERIMENT_RELAY_KIB"))}''')
 once('block = new(relayBlock)','block = make([]byte,guard.limit)')
 once('C.size_t(len(block)))','C.size_t(guard.readSize()),C.size_t(seRelayNormal))')
 once('uint32(r.events), block[:], b.log)','uint32(r.events), block[:seRelayNormal], b.log)')
 once('int(r.count) > len(block)','int(r.count) > guard.readSize()')
 once('f.pending[i] = append([]byte(nil), block[int(r.sent):int(r.count)]...)','problem=guard.keep(f,i,block[int(r.sent):int(r.count)])')
 once('if !more || problem != nil {','''guard.release(f,!more || problem!=nil)
  if !more || problem != nil {''')
 assert __debug__ and not dst.exists()
 dst.write_bytes(sp.check_output(['gofmt'],input=code.encode()))
if __name__=='__main__':patch(Path(sys.argv[1]),Path(sys.argv[2]),sys.argv[3])
