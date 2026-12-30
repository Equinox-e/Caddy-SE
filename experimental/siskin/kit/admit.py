"""Create Go build overlays on top of dispatch 28afca37. No SDK changes."""
import hashlib,json,subprocess as sp,sys
from pathlib import Path
here=Path(__file__).parent.resolve()
digest='ba3b69154e6097d42751e733561c63fcd5c33601be4abf730e7c20ff6fe67d5c'
def change(s,a,b):
 if s.count(a)!=1:raise ValueError((s.count(a),a))
 return s.replace(a,b)
def transform(s):
 s=change(s,'''// Only the owning Go loop writes this array, and only between pump
// invocations. Each slot contains an integer flow token and two fds.
// No Go pointer is stored here or kept across a return.''','''// Writers hold b.mu. A producer may fill a vacant entry while the
// consumer is in se_pump. Publish the entire pair with a release store.
// Only the consumer can invalidate or replace a live slot, and only
// after returning from se_pump. No Go pointer is retained by C.''')
 s=change(s,'} se_cell;', '''} se_cell;

_Static_assert(__atomic_always_lock_free(sizeof(uint64_t),0),"need atomic tags");
static int se_publish(se_cell *slot, uint64_t id, int down, int up) {
    if (!id || __atomic_load_n(&slot->id,__ATOMIC_ACQUIRE)) return 0;
    slot->downstream=down;
    slot->upstream=up;
    __atomic_store_n(&slot->id,id,__ATOMIC_RELEASE);
    return 1;
}''')
 s=change(s,'cell->id!=id','__atomic_load_n(&cell->id,__ATOMIC_ACQUIRE)!=id')
 s=change(s,'conns     map[uint64]*seFlow','''conns     map[uint64]*seFlow
    cells *[512]C.se_cell // lazily allocated, no pointers in this table''')
 s=change(s,'b.conns[f.id] = f','''b.conns[f.id] = f
    if b.cells==nil { b.cells=new([512]C.se_cell) }
    // Both interests are installed and ownership is now irrevocable.
    // Backpressure on the prefix must be resolved by Go first.
    if f.pending[0]==nil && f.interests==[2]uint32{unix.EPOLLIN,unix.EPOLLIN}{
        slot:=&b.cells[f.id%uint64(len(b.cells))]
        C.se_publish(slot, C.uint64_t(f.id),C.int(f.down),C.int(f.up))
    }''')
 s=change(s,'\tvar cells [512]C.se_cell\n','')
 s=change(s,'idle := len(b.conns) == 0','cells:=b.cells\n\t\tidle := len(b.conns) == 0')
 a=s.index('\t\tf := b.conns[id]')
 b=s.index('\t\tmore := true',a)
 s=s[:a]+'''        f:=b.conns[id]
        // A missing event can race publication. Invalidate under the
        // admission lock before stepping or closing this specific pair.
        // Never clear a newer or unrelated flow on a cache collision.
        if f!=nil && uint64(slot.id)==id {slot.id=0}
        b.mu.Unlock()
        if f==nil{continue}
'''+s[b:]
 s=change(s,'*slot = C.se_cell{id: C.uint64_t(id), downstream: C.int(f.down), upstream: C.int(f.up)}','''b.mu.Lock()
            if slot.id==0{
                *slot=C.se_cell{id:C.uint64_t(id),downstream:C.int(f.down),upstream:C.int(f.up)}
            }
            b.mu.Unlock()''')
 return s

def create(base,dest,mode):
 assert __debug__ and mode in ['offer','obscan','orbscan','half','halfscan','endingscan']
 dest.mkdir()
 for label in ('overlay','test'):
  cfg=json.loads((base/(label+'.json')).read_bytes())
  files=cfg['Replace']
  k,=[k for k in files if Path(k).name=='se_batch_linux.go']
  src=Path(files[k]).read_bytes()
  assert hashlib.sha256(src).hexdigest()==digest
  s=src.decode()
  if mode!='obscan':
   s=transform(s)
   if label=='test':
    test=here/'offer_test.go'
    assert test.is_file()
    files[str(Path(k).with_name('se_offer_linux_test.go'))]=str(test)
  if mode.startswith('half'):
   import half
   s=half.transform(s)
   if label=='test':files[str(Path(k).with_name('se_half_linux_test.go'))]=str(here/'half_test.go')
  if mode.endswith('scan'):
   if mode in ('obscan','orbscan'):
    import latency_early as latency
   else:
    import latency
   s=latency.add(s,files,dest)
  out=dest/'se_batch_linux.go'
  out.write_bytes(s.encode())
  sp.run(['gofmt','-w',out],check=True)
  files[k]=str(out.resolve())
  (dest/(label+'.json')).write_text(json.dumps(cfg,indent=2))
if __name__=='__main__':create(Path(sys.argv[1]).resolve(),Path(sys.argv[2]).resolve(),sys.argv[3])

