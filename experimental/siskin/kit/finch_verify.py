"""Recompute the complete Go type index in each ELF, independently of reflect."""
from pathlib import Path
import struct,hashlib,sys,json
from type_layout import inspect
def check(path):
 p=Path(path)
 (links,slots,_),_=inspect(p)
 b=p.read_bytes()
 length=struct.unpack_from('<Q', b,40)[0]
 size,num,ns=struct.unpack_from('<HHH',b,58)
 assert size==64
 entries=[struct.unpack_from('<IIQQQQIIQQ',b,length+i*size)for i in range(num)]
 tab=entries[ns]
 names=b[tab[4]:tab[4]+tab[5]]
 sections={names[r[0]:].split(b'\0')[0].decode('ascii'):r for r in entries if r[2]&2 and r[1]!=8}
 pc=sections['.gopclntab']
 mod=b.index(struct.pack('<QQ',pc[3],pc[3]+72))
 m=struct.unpack_from('<44Q',b,mod)
 total=m[38]-8
 assert len(links)<8*4092 and len(links)>1000 and links[0][0]==8 and links[-1][0]<=total
 assert all(j[0]%8==0 and 8<=j[0]<=total for j in links)
 values=[o-8 for o,k in links[::8]]
 expect=struct.pack('<4I',0x53450108,total,len(values),len(links))+struct.pack('<%dI'%len(values),*values)
 assert len(expect)<=16384 and b.count(expect)==1
 pos=b.index(expect)
 owner,=[n for n,s in sections.items()if s[4]<=pos and pos+16384<=s[4]+s[5]]
 assert owner in ('.noptrdata','.data','.rodata'),owner
 assert len(values)==(len(links)+7)//8
 assert b[pos+len(expect):pos+16380]==bytes(16380-len(expect))
 assert b[pos+16380:pos+16384]==struct.pack('<I',0x5E181008)
 def norm(x):
  if isinstance(x,tuple):return [norm(v)for v in x]
  if isinstance(x,bytes):return x.hex()
  return x
 primary=[norm((off,desc[0][:8]))for off,desc in links]
 series=[d[0][0]for o,d in links]
 assert sorted(series)==series
 return dict(sha=hashlib.sha256(b).hexdigest(),types=len(links),slots=len(slots),bytes=len(expect),
    entries=len(values),size=total,section=owner,table=hashlib.sha256(expect).hexdigest(),
    ordered=hashlib.sha256(json.dumps(primary,separators=(',',':')).encode()).hexdigest(),
    ties=sum(a==b for a,b in zip(series,series[1:])),cross=sum(i%8==0 and series[i-1]==series[i] for i in range(8,len(series),8)))
if __name__=='__main__':
 assert __debug__ and sys.argv[1:]
 for file in sys.argv[1:]:
  d=check(file)
  print(Path(file).name,*[d[k]for k in ('types','slots','bytes','entries','ties','cross','section','table')],flush=True)
