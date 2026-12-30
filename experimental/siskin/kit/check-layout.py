"""Verify every Go PC table in a pair of executable images."""
from pathlib import Path
import struct,hashlib,sys
b=Path(__file__).parent.resolve()
assert __debug__
def elf(path):
 s=path.read_bytes()
 assert s[:6]==b'\x7fELF\x02\x01' and struct.unpack_from('<H',s,16)[0]==2
 p=struct.unpack_from('<Q',s,40)[0]
 size,n,index=struct.unpack_from('<HHH',s,58)
 assert size==64
 h=[struct.unpack_from('<IIQQQQIIQQ',s,p+i*size)for i in range(n)]
 st=h[index]
 z=s[st[4]:st[4]+st[5]]
 sections={z[e[0]:].split(b'\0')[0].decode('ascii'):e for e in h if e[1]!=8}
 return s,sections
def extract(src,h):return src[h[4]:h[4]+h[5]]

def load_file(slug):
 s,sections=elf(b/slug/'caddy-se')
 v=extract(s,sections['.gopclntab'])
 magic,count,nf,txt,names,cu,files,pctab,ph=struct.unpack_from('<9Q',v,0)
 assert magic==0x8010000fffffff1 and count<1000000 and ph<len(v)
 assert 72<=names<cu<files<pctab<ph
 base=ph+(8*count+4)
 meta=v[ph:base]
 assert len(meta)==8*count+4
 # _func, Go 1.27.2, ELF64. Keep offsets outside this tuple untouched.
 slots=[]
 pcdata=[]
 other=[]
 for i in range(count):
  start,ptr,end=struct.unpack_from('<III',v,ph+8*i)
  p=ph+ptr
  assert p>=base and start<=end and struct.unpack_from('<I',v,p)[0]==start
  n=struct.unpack_from('<I',v,p+28)[0]
  nd=v[p+43]
  assert n<=256 and nd<=255
  for x in range(3):slots.append(p+16+4*x)
  for x in range(n):slots.append(p+44+4*x)
  for x in range(nd):other.append(p+44+4*(n+x))
  assert p+44+4*(n+nd)<=len(v)
 first=[struct.unpack_from('<I',v,i)[0]for i in slots]
 assert all(0<=idx<ph-pctab for idx in first)
 assert len(set(slots))==len(slots)
 # Find runtime.gofunc through moduledata. Addresses must point inside
 # this executable's Go read-only table blob, just after the descriptors.
 p0=s.find(struct.pack('<QQ',sections['.gopclntab'][3],sections['.gopclntab'][3]+72))
 m=struct.unpack_from('<68Q',s,p0)
 choices=[k-sections['.gopclntab'][3]for k in m if 0<=k-sections['.gopclntab'][3]-p-44-4*(n+nd)<128]
 assert len(set(choices))==1,choices
 basefunc=choices[0]
 fdoffs=[struct.unpack_from('<I',v,i)[0]for i in other]
 assert all(ix==0xffffffff or 0<=ix<len(v)-basefunc for ix in fdoffs)
 return dict(slug=slug,sha=hashlib.sha256(s).hexdigest(),table=v,n=count,start=pctab,limit=ph,slots=slots,values=first,other=other,fdoffs=fdoffs,basefunc=basefunc)
def verify(left,right,fd=False):
 a,t=map(load_file,[left,right])
 for k in ('n','start','limit','slots','other','basefunc'):
  assert a[k]==t[k],k
 def clear(z):
  body=bytearray(z['table'])
  body[z['start']:z['limit']]=bytes(z['limit']-z['start'])
  for ix in z['slots']:struct.pack_into('<I',body,ix,0)
  if fd:
   for ix in z['other']:struct.pack_into('<I',body,ix,0)
   del body[z['basefunc']:]
  return body
 assert clear(a)==clear(t)
 print('Go 1.27.2 functions',a['n'],'images',a['sha'][:12],t['sha'][:12])
 def compare(key,null,lo,hi):
  x=a[key];y=t[key]
  z=dict(zip(x,y,strict=True))
  assert len(z)==len(set(y)) and z.get(null,null)==null
  assert all(z[u]==v for u,v in zip(x,y))
  z.pop(null,None)
  def chunks(values,record):
   start=record[lo]
   limit=record[hi]if hi else len(record['table'])
   q=sorted(set(values))
   assert q[0]==(1 if hi else 0)
   return {i:record['table'][start+i:start+j]for i,j in zip(q,q[1:]+[limit-start])}
  v=chunks(z.keys(),a);w=chunks(z.values(),t)
  moved=0;pad=0
  for i,j in z.items():
   left=v[i];right=w[j]
   if left!=right:
    # Newly aligned final symbol or alignment padding only.
    a1,a2=sorted([left,right],key=len)
    assert a2.startswith(a1) and not any(a2[len(a1):]) and len(a2)-len(a1)<(8 if hi else 64),(key,i,j,len(left),len(right))
    pad+=1
   moved+=i!=j
  assert moved>0
  print(key,'all offsets',len(x),'unique symbols',len(z),'moved',moved,'padding',pad)
 compare('values',0,'start','limit')
 if fd:compare('fdoffs',0xffffffff,'basefunc',None)
 print('verified')
if __name__=='__main__':verify(sys.argv[1],sys.argv[2],len(sys.argv)==4 and sys.argv[3]=='fd')
