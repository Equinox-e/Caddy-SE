from pathlib import Path
import hashlib,sys,subprocess as sp,json
import park
here=Path(__file__).parent
def read(n):return (here/n).read_text('utf-8-sig')
def write(base,dest):
 assert __debug__
 dest.mkdir(exist_ok=True)
 for name in ['overlay','test']:
  d=json.loads((base/(name+'.json')).read_bytes())
  p=d['Replace']
  k,=[k for k in p if Path(k).name=='se_batch_linux.go']
  src=Path(p[k]).read_bytes()
  assert hashlib.sha256(src).hexdigest()=='b6690bcdc8c56aaecad0a1c1cd0d731a0185e16ebdc7875047da81656bbb822f'
  original=src.decode()
  s=park.edit(original)
  gate='//go:build linux && amd64 && se_ready && se_nonblocking'
  assert s.count(gate)==1
  s=s.replace(gate,gate+' && cgo')
  s=s.replace('package l4proxy\n','package l4proxy\n\n'+read('pump.c.txt'))
  s=s[:s.index('var ev [64]unix.EpollEvent')]+read('pump.go.txt')
  out=dest/'se_batch_linux.go'
  out.write_bytes(s.encode())
  fallback=dest/'se_plain_linux.go'
  fallback.write_bytes(original.replace(gate,gate+' && !cgo').encode())
  sp.run(['gofmt','-w',out,fallback],check=True)
  p[k]=str(out.resolve())
  p[str(Path(k).with_name(fallback.name))]=str(fallback.resolve())
  if name=='test':
   for file in ('park','pump'):
    if not (here/(file+'_test.go')).is_file():continue
    dest_test=dest/('se_'+file+'_linux_test.go')
    body=read(file+'_test.go').replace(gate+'\n',gate+' && cgo\n')
    dest_test.write_bytes(body.encode())
    sp.run(['gofmt','-w',dest_test],check=True)
    p[str(Path(k).with_name(dest_test.name))]=str(dest_test.resolve())
  (dest/(name+'.json')).write_text(json.dumps(d,indent=2))
if __name__=='__main__':write(*map(lambda a:Path(a).resolve(),sys.argv[1:3]))

