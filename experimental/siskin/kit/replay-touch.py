"""Map observed entries to Go function names. Only code placement changes."""
from pathlib import Path
import sys,hashlib,subprocess as sp,json,re,collections
here=Path(__file__).parent.resolve()
assert __debug__
def main():
 target=sys.argv[1]
 assert target.isalpha()
 path=here/'touch-symbols.json'
 assert hashlib.sha256(path.read_bytes()).hexdigest()=='d3dec7b490976a539b7ac8930df6649ea80bb19f47eaed8d78c6b281fed29b67'
 names=json.loads(path.read_bytes())
 assert len(names)>3500 and all(isinstance(s,str) and s and k in (1,2)for s,k in names.items())
 out=here/(target+'-link')
 out.mkdir(exist_ok=True)
 base=here/'layout-tool'
 mapping=json.loads((base/'overlay.json').read_text('utf-8-sig'))['Replace']
 orig=next(f for f in mapping if Path(f).name=='bedolaga_text_order.go')
 src=Path(mapping[orig]).read_text()
 needle='order := bedolagaStartupOrder(names, callees)'
 assert src.count(needle)==1
 new=src.replace(needle,needle+'''
    // This profile guides placement only. Unlisted symbols retain the
    // startup order, and all symbols keep their original code and targets.
    order = seObservedOrder(names, order)''')
 new+="""
// seObservedOrder is a stable partition with a deterministic fallback.
func seObservedOrder(names []string, original []int) []int {
    var buckets [4][]int
    for _,i:=range original {
        pos:=seObservedSymbols[names[i]]
        if pos==0 {pos=3}
        buckets[pos]=append(buckets[pos],i)
    }
    out:=make([]int,0,len(original))
    for _,level:=range []int{1,2,3} {out=append(out,buckets[level]...)}
    return out
}

var seObservedSymbols=map[string]uint8{
"""
 # Omit any private path metadata and retain only linker function names.
 new+=''.join(json.dumps(s,ensure_ascii=False)+':'+str(n)+',\n' for s,n in sorted(names.items()))+'}\n'
 def write(n,b):
  p=out/n
  if not p.exists():p.write_bytes(b)
  assert p.read_bytes()==b, n
  return str(p)
 mapping[orig]=write('order.go',sp.check_output(['gofmt'],input=new.encode()))
 test=next(f for f in mapping if Path(f).name=='bedolaga_text_order_test.go')
 t=Path(mapping[test]).read_text()+'''
func TestBedolagaStartupOrderObserved(t *testing.T) {
 var first,second string
 for k,n:=range seObservedSymbols{
     if n==1{first=k}
     if n==2{second=k}
 }
 if first==""||second==""{t.Fatal("empty partition")}
 names:=[]string{"test.first",first,second,"test.next",first}
 got:=seObservedOrder(names,[]int{3,4,0,2,1})
 want:=[]int{4,1,2,3,0}
 if len(got)!=len(want){t.Fatal(got)}
 for i,k:=range got{if k!=want[i]{t.Fatal(got)}}
}
'''
 mapping[test]=write('order_test.go',sp.check_output(['gofmt'],input=t.encode()))
 write('symbols.json',json.dumps(names,sort_keys=True,ensure_ascii=False,indent=2).encode())
 write('overlay.json',json.dumps({'Replace':mapping},indent=2).encode())
 print(target,'profile',hashlib.sha256((out/'symbols.json').read_bytes()).hexdigest())
if __name__=='__main__':main()
