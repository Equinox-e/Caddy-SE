"""Cross-check a Go 1.27.2 linux/amd64 type layout change against its baseline."""
from pathlib import Path
import struct,hashlib,sys
def inspect(path):
 s=Path(path).read_bytes()
 assert __debug__ and s[:6]==b'\x7fELF\x02\x01' and struct.unpack_from('<HH',s,16)==(2,62)
 p=struct.unpack_from('<Q',s,40)[0]
 size,n,index=struct.unpack_from('<HHH',s,58)
 assert size==64
 h=[struct.unpack_from('<IIQQQQIIQQ',s,p+i*size)for i in range(n)]
 st=h[index]
 z=s[st[4]:st[4]+st[5]]
 sections={z[e[0]:].split(b'\0')[0].decode('ascii'):e for e in h if e[2]&2 }
 pc=sections['.gopclntab']
 mod=s.find(struct.pack('<QQ',pc[3],pc[3]+72))
 assert mod>0
 m=struct.unpack_from('<44Q',s,mod)
 th=sections['.go.type']
 a,lim,end,itab,total=m[37:42]
 assert a==th[3] and 0<lim<itab and end-a==itab+total==th[5]
 raw=s[th[4]:th[4]+th[5]]
 def name(i):
  if i==0:return b''
  assert 0<i<itab
  i+=1
  n=0
  for x in range(5):
   word=raw[i];i+=1
   n|=(word&127)<<(x*7)
   if word<128:break
  else:raise ValueError('name size')
  assert i+n<itab
  return raw[i:i+n]
 def fnptr(addr):
  if not a<=addr<end:return addr
  fn=struct.unpack_from('<Q',raw,addr-a)[0]
  assert sections['.text'][3]<=fn<sections['.text'][3]+sections['.text'][5]
  return ('fn',fn)
 def key(i):
  if i==0:return None
  assert 0<i<itab and i%8==0
  size,ptr,h,fl,al,fa,k,eq,gc,off,po=struct.unpack_from('<QQIBBBBQQii',raw,i)
  assert 0<k<=26 and fa in [1,2,4,8] and al in [1,2,4,8] and size>=ptr and ptr%8==0
  text=name(off)
  assert not fl&2 or text.startswith(b'*')
  eq=fnptr(eq)
  if gc:
   region,=[(key,recd) for key,recd in sections.items()if recd[3]<=gc<recd[3]+recd[5] and (key!='.tbss')]
   key_name,hdr=region
   if hdr[1]==8:
    assert key_name in ('.bss','.noptrbss') and 0<=gc-hdr[3]<=hdr[5]-8
    gc=('zero',key_name,hdr[5],gc-hdr[3])
   else:
    assert hdr[1]==1 and not hdr[2]&1
    assert gc+(ptr+63)//64<=hdr[3]+hdr[5]
    start=hdr[4]+gc-hdr[3]
    gc=(gc,s[start:start+(ptr+63)//64])
  return (text[1:]if fl&2 else text,h,k,fl,size,ptr,al,fa,eq,gc)
 def ptr(i):
  addr=struct.unpack_from('<Q',raw,i)[0]
  return key(addr-a) if addr else None
 def sig(i):
  k=key(i)
  extra=0
  members=[]
  kind=k[2]
  base={17:72,18:64,19:56,20:80,21:136,22:56,23:56,25:80}.get(kind,48)
  ptrtype=key(struct.unpack_from('<i',raw,i+44)[0])
  method_count=0;pkg=None;common=0
  if k[3]&1:
   pkg,method_count,exported,start,reserved=struct.unpack_from('<iHHII',raw,i+base)
   pkg=name(pkg)
   assert method_count>=exported and not reserved
   common=16
  pos=i+base+common
  if kind in (17,18,21,22,23):
   members=[ptr(i+48)]
   if kind==17:members.extend([ptr(i+56),struct.unpack_from('<Q',raw,i+64)[0]])
   if kind==18:members.append(struct.unpack_from('<Q',raw,i+56)[0])
   if kind==21:members.extend([ptr(i+56),ptr(i+64),fnptr(struct.unpack_from('<Q',raw,i+72)[0]),raw[i+80:i+base]])
  if kind==19:
   ni,no=struct.unpack_from('<HH',raw,i+48)
   cnt=ni+(no&32767)
   members=[ni,no]+[ptr(pos+j*8) for j in range(cnt)]
   extra=cnt*8
  if kind in (20,25):
   package,tab,cnt,cap=struct.unpack_from('<QQQQ',raw,i+48)
   assert cnt==cap and cnt<20000 and (tab==a+pos or cnt==0)
   members.append(name(package-a) if package else None)
   if kind==20:
    for j in range(cnt):
     label,mt=struct.unpack_from('<ii',raw,pos+j*8)
     members.append((name(label),key(mt) if mt>0 else mt))
    extra=cnt*8
   else:
    for j in range(cnt):
     label,ft,off=struct.unpack_from('<QQQ',raw,pos+j*24)
     members.append((name(label-a),key(ft-a),off))
    extra=cnt*24
  if method_count:
   assert start==extra+common
   for j in range(method_count):
    label,mt,ifn,tfn=struct.unpack_from('<iiii',raw,pos+extra+16*j)
    members.append((name(label),key(mt)if mt>0 else mt,ifn,tfn))
  return (k,ptrtype,pkg,tuple(members)),base+extra+common+16*method_count
 links=[]
 pos=8
 while pos<lim:
  desc,step=sig(pos)
  links.append((pos,desc))
  pos+=(step+7)&~7
 assert pos==lim and len(links)>1000
 assert [z[1][0][0]for z in links]==sorted(z[1][0][0] for z in links)
 records=[]
 pages=set()
 pos=itab
 while pos<itab+total:
  inter,typ,hh,fun=struct.unpack_from('<QQQQ',raw,pos)
  left=key(inter-a);right=key(typ-a)
  assert left[2]==20 and hh==right[1]
  n=struct.unpack_from('<Q',raw,inter-a+64)[0] if fun else 1
  assert 0<n<1024
  step=24+8*n
  records.append((left,right,raw[pos+16:pos+step]))
  pages.update(((v-a+th[4]+16)//65536 for v in (inter,typ)))
  pos+=step
 assert pos==itab+total
 return (links,records,s[pc[4]:pc[4]+pc[5]]),len(pages)
def verify(left,right):
 one,n=inspect(left)
 two,m=inspect(right)
 for k,x,y in zip(('ordered typelinks','interface slots','Go pc metadata'),one,two,strict=True):
  assert len(x)==len(y),(k,len(x),len(y))
  if x!=y:raise ValueError((k,next(j for j,(p,q)in enumerate(zip(x,y))if p!=q)))
  print(k,len(x))
 print('64KiB regions with interface type hashes',n,m)
if __name__=='__main__':verify(*sys.argv[1:])
