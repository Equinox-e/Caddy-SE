"""Map observed entries to Go function names. Change code and immutable metadata layout."""
from pathlib import Path
import sys,hashlib,subprocess as sp,json,re,collections
here=Path(__file__).parent.resolve()
assert __debug__
def main():
 target=sys.argv[1]
 assert target.isalpha()
 path=here/'rune-symbols.json'
 assert hashlib.sha256(path.read_bytes()).hexdigest()=='f34cb857c6ddc3f7b09987378a756aab3dc4110abab7c42661908fb851497a0b'
 names=json.loads(path.read_bytes())
 assert len(names)>3500 and all(isinstance(s,str) and s and k in (1,2,3)for s,k in names.items())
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
    var buckets [5][]int
    for _,i:=range original {
        pos:=seObservedSymbols[names[i]]
        if pos==0 {pos=4}
        buckets[pos]=append(buckets[pos],i)
    }
    out:=make([]int,0,len(original))
    for _,level:=range []int{1,2,3,4} {out=append(out,buckets[level]...)}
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
 var first,second,third string
 for k,n:=range seObservedSymbols{
     if n==1{first=k}
     if n==2{second=k}
     if n==3{third=k}
 }
 if first==""||second==""||third==""{t.Fatal("empty partition")}
 names:=[]string{"test.first",first,second,"test.next",first,third}
 got:=seObservedOrder(names,[]int{3,4,5,0,2,1})
 want:=[]int{4,1,2,5,3,0}
 if len(got)!=len(want){t.Fatal(got)}
 for i,k:=range got{if k!=want[i]{t.Fatal(got)}}
}
'''
 mapping[test]=write('order_test.go',sp.check_output(['gofmt'],input=t.encode()))
 write('symbols.json',json.dumps(names,sort_keys=True,ensure_ascii=False,indent=2).encode())
 # Reorder only references to complete pc-value symbols. The existing
 # saveOffset implementation still emits every original symbol once.
 pcln=Path(orig).parent/'pcln.go'
 assert hashlib.sha256(pcln.read_bytes()).hexdigest()=='6562c101bb8555579af885b2ea016007d76db7fccf00de993ac0398e25cb0e99'
 body=pcln.read_text()
 lo=body.index('func (state *pclntab) generatePctab(')
 insert=body.index('	for _, s := range funcs {',body.index('	var pcdata []loader.Sym',lo))
 assert insert<body.index('func (state *pclntab) generateFuncdata(')
 warm='''
    // Keep stack walking tables for the profile in a compact prefix.
    // Membership influences only the order of the original offsets.
    // PcFile, PcLine, inline metadata and any cold entries follow in
    // the standard loop below. It checks 'seen' by loader.Sym.
    for _, s := range funcs {
        if seObservedSymbols[ldr.SymName(s)] == 0 { continue }
        fi:=ldr.FuncInfo(s)
        if !fi.Valid(){ continue }
        fi.Preload()
        pcsp, _, _, _, pcdata = ldr.PcdataAuxs(s,pcdata)
        saveOffset(pcsp)
        for i,k:=range pcdata{
            if i==abi.PCDATA_StackMapIndex || i==abi.PCDATA_UnsafePoint { saveOffset(k) }
        }
    }
'''
 body=body[:insert]+warm+body[insert:]
 # Stable order for the already-aligned, already-deduplicated stack
 # maps. Do not change the required alignment or any mark/reachability.
 lo=body.index('func (state *pclntab) generateFuncdata(')
 hi=body.index('func (state *pclntab) generateFunctab(',lo)
 part=body[lo:hi]
 def patch(a,b):
  nonlocal part
  assert part.count(a)==1,a
  part=part.replace(a,b)
 patch('seen := make(map[loader.Sym]struct{}, len(funcs))','''seen := make(map[loader.Sym]struct{}, len(funcs))
    stackMaps:=make(map[loader.Sym]bool)''')
 patch('if _, ok := seen[fdSym]; !ok {','''if j<=abi.FUNCDATA_StackObjects && seObservedSymbols[ldr.SymName(s)]!=0 {
                stackMaps[fdSym]=true
            }
            if _, ok := seen[fdSym]; !ok {''')
 patch('return -cmp.Compare(aAlign, bAlign)','''if aAlign==bAlign && stackMaps[a]!=stackMaps[b] {
            if stackMaps[a]{return -1}
            return 1
        }
        return -cmp.Compare(aAlign,bAlign)''')
 body=body[:lo]+part+body[hi:]
 assert str(pcln)not in mapping
 mapping[str(pcln)]=write('pcln.go',sp.check_output(['gofmt'],input=body.encode()))
 # Reorder a subset of non-typelink records and Go strings.
 # Use existing references, never the addresses chosen by an earlier link.
 d=Path(orig).parent/'data.go'
 assert str(d) not in mapping
 assert hashlib.sha256(d.read_bytes()).hexdigest()=='2f51cea9197f1fc3dc4ccb62738f807400817a9759b960c5fbcf4403d7f5f08d'
 dt=d.read_text()
 def edit(needle,replacement):
  nonlocal dt
  assert dt.count(needle)==1,needle
  dt=dt.replace(needle,replacement)
 edit('type dodataState struct {','''type dodataState struct {
    // All profile marks are immutable before the parallel sorts.
    seStartup map[loader.Sym]bool''')
 ins='state.makeRelroForSharedLib(ctxt)'
 edit(ins,ins+'''
    if ctxt.IsELF && ctxt.Arch.PtrSize==8 && !ctxt.DynlinkingGo(){
        warm:=make(map[loader.Sym]bool)
        mark:=func(x loader.Sym){
            if x==0{return}
            relocs:=ldr.Relocs(x)
            for i:=0;i<relocs.Count();i++{
                r:=relocs.At(i)
                target:=r.Sym()
                if target!=0 && ldr.AttrReachable(target) && (state.symType(target)==sym.STYPE || state.symType(target)==sym.SGOSTRING){
                    warm[target]=true
                }
            }
        }
        // Types used directly by observed code, and both sides of
        // existing interface tables, are visited when the module loads.
        for _,id:=range ctxt.Textp{
            if id!=0 && seObservedSymbols[ldr.SymName(id)]!=0{mark(id)}
        }
        for _,id:=range state.data[sym.STYPE]{
            if ldr.IsItab(id){mark(id)}
        }
        state.seStartup=warm
    }''')
 start='// Find the end of the typelink descriptors.'
 edit(start,'''// Only move ordinary nonzero, non-typelink records. Do not
        // change even the tie order of equal display names: sort those
        // with the stock algorithm before this stable partition.
        if len(state.seStartup)!=0 {
            a:=0
            for a<len(sl) && !sl[a].isItab {
                x:=sl[a]
                if x.sym!=typeStar && x.sym!=head && x.sym!=tail && !x.isTypelink && x.sz>0{break}
                a++
            }
            b:=a
            for b<len(sl) && !sl[b].isItab && sl[b].sym!=tail {b++}
            ok:=true
            for i:=a;i<b;i++{
                x:=sl[i]
                if x.sym==head || x.sym==typeStar || x.isTypelink || x.sz<=0 {ok=false;break}
            }
            if ok && a<b {
                entries:=sl[a:b]
                sort.SliceStable(entries,func(i,j int)bool{
                    return state.seStartup[entries[i].sym] && !state.seStartup[entries[j].sym]
                })
            }
        }
        '''+start)
 after='// Set alignment, construct result'
 edit(after,'''// Only move byte-aligned nonempty Go strings. Zero-size
    // and special symbols, stores and relocation targets are not changed.
    if symn==sym.SGOSTRING && head==0 && tail==0 && len(state.seStartup)>0 {
        a:=0
        for a<len(sl) && sl[a].sz==0{a++}
        entries:=sl[a:]
        ok:=true
        for _,x:=range entries{
            if x.sym==zerobase || x.sz<=0 || symalign(ldr,x.sym)!=1 {ok=false;break}
        }
        if ok{
            sort.SliceStable(entries,func(i,j int)bool{
                return state.seStartup[entries[i].sym] && !state.seStartup[entries[j].sym]
            })
        }
    }
    '''+after)
 # Use the same order as the standard type region. Store a byte
 # displacement, never a pointer, for the first descriptor in every block.
 # The ordinary table remains available via runtime's public entry points.
 a='typeLinkSize := int64(ctxt.Arch.PtrSize)'
 b='typeLinkSize += sl[i].sz'
 c='su.SetUint(ctxt.Arch, ctxt.moduledataTypeDescOffset, uint64(typeLinkSize))'
 edit(a,a+'''
    var seBlocks []uint32
    var seCount int
    seTable := ldr.Lookup("reflect.seReadIndex", 0)
    seEnabled := seTable!=0 && ldr.AttrReachable(seTable) && ctxt.IsELF &&
        ctxt.Arch.PtrSize==8 && !ctxt.DynlinkingGo()
    if seEnabled && ldr.SymSize(seTable)!=16384 { Errorf("bad SE type index length") }
 ''')
 edit(b,'''if seEnabled {
        if typeLinkSize >= 1<<31 || typeLinkSize&7!=0 || sl[i].sz<=0 {
            seEnabled=false
        } else if seCount%8==0 {
            seBlocks=append(seBlocks,uint32(typeLinkSize-8))
        }
        seCount++
    }
    '''+b)
 edit(c,c+'''
    if seEnabled && len(seBlocks)>0 && len(seBlocks)<=4092 && typeLinkSize<1<<31 {
        seUpdate:=ldr.MakeSymbolUpdater(seTable)
        seUpdate.SetUint32(ctxt.Arch,0,0x53450108)
        seUpdate.SetUint32(ctxt.Arch,4,uint32(typeLinkSize-8))
        seUpdate.SetUint32(ctxt.Arch,8,uint32(len(seBlocks)))
        seUpdate.SetUint32(ctxt.Arch,12,uint32(seCount))
        for j,off:=range seBlocks {seUpdate.SetUint32(ctxt.Arch,16+int64(j)*4,off)}
    }
 ''')
 mapping[str(d)]=write('data.go',sp.check_output(['gofmt'],input=dt.encode()))
 # The normal Go link plan is passed to the build-side wrapper only
 # for the named Windows cross-build. Native Linux uses LLD directly.
 link_orig=Path(orig).parent/'lib.go'
 raw=Path(mapping[str(link_orig)]).read_bytes()
 assert hashlib.sha256(raw).hexdigest()=='3f41bbef0501594c59266593b47a9c03be8ed0131a1db530783298cbac95bcce'
 code=raw.decode()
 m='cmd := exec.Command(argv[0], argv[1:]...)'
 assert code.count(m)==1
 code=code.replace(m,'''if v:=os.Getenv("SE_ELF_RELINK");v!="" && ctxt.IsELF{
        py:=os.Getenv("SE_ELF_PYTHON")
        if py==""{Exitf("missing cross-build interpreter 5b7706faf284")}
        argv=append([]string{py,"-I",v},argv...)
    }
    '''+m)
 mapping[str(link_orig)]=write("lib.go",sp.check_output(["gofmt"],input=code.encode()))
 write('overlay.json',json.dumps({'Replace':mapping},indent=2).encode())
 print(target,'profile',hashlib.sha256((out/'symbols.json').read_bytes()).hexdigest())
if __name__=='__main__':main()
