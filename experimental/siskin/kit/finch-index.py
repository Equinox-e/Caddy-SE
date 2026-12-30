"""Space experiment for the sorted descriptor table of a single Go 1.27.2 module."""
from pathlib import Path
import hashlib,sys,subprocess as sp,json
here=Path(__file__).parent.resolve()
def produce():
 assert __debug__ and sp.check_output(['go','env','GOVERSION']).strip()==b'go1.27.2'
 root=Path(sp.check_output(['go','env','GOROOT'],text=True).strip()).resolve()/'src'
 def src(f,h):
  b=(root/f).read_bytes()
  assert hashlib.sha256(b).hexdigest()==h,f
  return b.decode()
 def write(n,s):
  p=here/n
  b=sp.check_output(['gofmt'],input=s.encode())
  if not p.exists():
   with p.open('xb') as f:f.write(b)
  assert p.read_bytes()==b
  return str(p)
 # Verify the original descriptor traversal as well as both overlay inputs.
 src('runtime/type.go','4e8526f01eeec54b6ca974bb99982fa05fe63c20216593baa11e835ffa92321a')
 a=src('runtime/runtime1.go','3eee37fa8927b469e4f746598d79a6df3efc58f85e0ccd2ecddc88075ad75dd1')
 b=src('reflect/type.go','8ed9d931a7e5606ba747f86aca2d7618d8a895dcf1b5a4bdf8a5af03cc4705ca')
 a+="""
// Reflect can use an immutable finch index over the main module when
// the sorted descriptor region is contiguous. A newly loaded plugin
// immediately sends the next lookup back to the full implementation.
// The start and final offset match moduleTypelinks in runtime/type.go.
//go:linknamestd reflect_seTypeRegion reflect.seTypeRegion
func reflect_seTypeRegion() (unsafe.Pointer, uintptr) {
 modules:=activeModules()
 if len(modules)!=1 {return nil,0}
 md:=modules[0]
 if md.typemap!=nil || md.typedesclen<=goarch.PtrSize || md.typedesclen>1<<31 {return nil,0}
 return unsafe.Pointer(md.types+goarch.PtrSize),md.typedesclen-goarch.PtrSize
}
"""
 mark='// typesByString returns all known types'
 assert b.count(mark)==1 and b.count('func typesByString(s string) []*abi.Type {')==1
 b=b.replace(mark,"""//go:linknamestd seTypeRegion
func seTypeRegion() (unsafe.Pointer, uintptr)

// finch-link writes offsets in the original descriptor order. Entries
// start at the first user descriptor. The sentinel and an unsupported
// image size select the ordinary implementation without a local cache.
var seReadIndex=[4096]uint32{0x53450000,4095:0x5E181008}

func seIndexOffsets(size uintptr) []uint32 {
 n:=seReadIndex[2]
 if seReadIndex[0]!=0x53450108 || uintptr(seReadIndex[1])!=size ||
    n==0 || n>4092 || seReadIndex[3]==0 || seReadIndex[3]>8*4092 ||
    n!=(seReadIndex[3]+7)/8 || seReadIndex[4]!=0 ||
    uintptr(seReadIndex[3+n])>=size {return nil}
 return seReadIndex[4:4+n:4+n]
}

// Binary-search the first descriptor of each group. Start one block
// earlier because several descriptors can have the same display name,
// including across a boundary. The sort and every identity are unchanged.
func seTypeSearch(base unsafe.Pointer,size uintptr,s string)([]*abi.Type,bool){
 offsets:=seIndexOffsets(size)
 if base==nil || len(offsets)==0 || size<unsafe.Sizeof(abi.Type{}) {return nil,false}
 lookup:=func(off uintptr)*abi.Type{
  if off%goarch.PtrSize!=0 || off>size-unsafe.Sizeof(abi.Type{}){return nil}
  return (*abi.Type)(unsafe.Add(base,off))
 }
 i,j:=0,len(offsets)
 for i<j {
  h:=int(uint(i+j)>>1)
  t:=lookup(uintptr(offsets[h]))
  if t==nil{return nil,false}
  if stringFor(t)<s{i=h+1}else{j=h}
 }
 if i>0{i--}
 var out []*abi.Type
 for off:=uintptr(offsets[i]);off<size;{
  t:=lookup(off)
  if t==nil{return nil,false}
  name:=stringFor(t)
  if name>s {break}
  if name==s {out=append(out,t)}
  sz:=uintptr(t.DescriptorSize())
  if sz==0 || sz>size-off {return nil,false}
  off+=align(sz,goarch.PtrSize)
 }
 return out,true
}

"""+mark)
 b=b.replace('func typesByString(s string) []*abi.Type {','''func typesByString(s string) []*abi.Type {
 if base,size:=seTypeRegion();base!=nil{
  if result,ok:=seTypeSearch(base,size,s);ok{return result}
 }
 return seDenseSearch(s)
}

func seDenseSearch(s string) []*abi.Type {''')
 overlay={str(root/'runtime/runtime1.go'):write('finch_runtime.go',a),str(root/'reflect/type.go'):write('finch_type.go',b)}
 tests=dict(overlay)
 for name in ['finch_index_test.go','finch_compare_test.go']:
  assert not (root/'reflect'/name).exists()
  tests[str(root/'reflect'/name)]=write('checked_'+name,(here/name).read_text('utf-8-sig'))
 for label,data in [('finch',overlay),('finch-tests',tests)]:
  (here/(label+'.json')).write_text(json.dumps({'Replace':data},indent=2))
if __name__=='__main__':produce()
