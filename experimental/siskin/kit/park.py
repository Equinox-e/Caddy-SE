from pathlib import Path
import hashlib,sys,subprocess as sp,json
here=Path(__file__).parent
def edit(s):
 def sub(a,b):
  nonlocal s
  assert s.count(a)==1,(a,s.count(a))
  s=s.replace(a,b)
 def between(first,last,body):
  i=s.index(first); j=s.index(last,i)
  sub(s[i:j],body)
 sub('\t"errors"\n','')
 sub('\t"os"\n','\t"runtime"\n')
 sub('\t"time"\n','')
 between('\tworker *os.File','\tlog    *zap.Logger','''	ep int
	signal chan struct{}
	dedicated bool // holds one sePollSlots entry, protected by mu
''')
 between('\tif e = unix.SetNonblock(ep, true);','\tgo b.run()', '''	b := &seBatch{ep:ep, signal:make(chan struct{},1), log: log, path: path, conns: make(map[uint64]*seFlow), done: make(chan struct{})}
''')
 sub('// When this returns false','''// Bound the number of threads that may block in an active relay. A
// cold listener owns no thread. A saturated budget falls back to the
// existing handler before an upstream socket or a duplicate is created.
var sePollSlots = make(chan struct{}, min(16, 2*runtime.GOMAXPROCS(0)))

func (b *seBatch) releaseSlot() {
 if b.dedicated {
  b.dedicated=false
  <-sePollSlots
 }
}
func (b *seBatch) notify() {
 select {
 case b.signal <- struct{}{}:
 default:
 }
}

// When this returns false''')
 sub('\t// Duplicate before dialing.', '''	first:=!b.dedicated
	if first {
	 select {
	 case sePollSlots<-struct{}{}: b.dedicated=true
	 default: return false,nil
	 }
	 defer func(){if len(b.conns)==0{b.releaseSlot()}}()
	}
	// Duplicate before dialing.''')
 sub('f.sync(int(b.worker.Fd()), fd)','f.sync(b.ep,fd)')
 sub('b.conns[f.id] = f\n','b.conns[f.id] = f\n if first{ b.notify() }\n')
 between('\tword := [8]byte{1}','\n}\nfunc (f *seFlow) finish()', '''	// An active worker must keep draining until both halves close.
	// An idle one only needs a Go wake-up to notice the drain.
	b.notify()''')
 sub('\t\t_ = unix.Close(b.wake)\n\t\t_ = b.worker.Close()', '''		b.releaseSlot()
		_ = unix.Close(b.ep)''')
 between('\tvar n int\n\tvar err error','\t\tif err != nil {\n\t\t\tb.log.Error("Unix relay poll"', '''	var block *relayBlock
	ep:=b.ep
	for {
	 b.mu.Lock()
	 idle:=len(b.conns)==0
	 stop:=b.closed && idle
	 if idle{ b.releaseSlot() }
	 b.mu.Unlock()
	 if stop{return}
	 if idle{
	  <-b.signal
	  continue
	 }
	 // This must enter the Go syscall state: a blocking RawSyscall would
	 // pin the only P. There is no second epoll registration on this fd.
	 n,err:=unix.EpollWait(ep,ev[:],-1)
	 if err==unix.EINTR{continue}
''')
 between('\t\t\tif v == 0 {','\t\t\tb.mu.Lock()','')
 sub('''		b.mu.Lock()
		stop := b.closed && len(b.conns) == 0
		b.mu.Unlock()
		if stop {
			return
		}
''','')
 return s

def write(base,dest,mode='park'):
 assert __debug__ and mode=='park'
 dest.mkdir(exist_ok=True)
 changes={}
 for name in ['overlay','test']:
  d=json.loads((base/(name+'.json')).read_bytes())
  p=d['Replace']
  k,=[k for k in p if Path(k).name=='se_batch_linux.go']
  src=Path(p[k]).read_bytes()
  assert hashlib.sha256(src).hexdigest()=='b6690bcdc8c56aaecad0a1c1cd0d731a0185e16ebdc7875047da81656bbb822f'
  out=dest/'se_batch_linux.go'
  out.write_bytes(edit(src.decode()).encode())
  sp.run(['gofmt','-w',out],check=True)
  p[k]=str(out.resolve())
  if name=='test':
   p[str(Path(k).with_name('se_park_linux_test.go'))]=str(here/'park_test.go')
  (dest/(name+'.json')).write_text(json.dumps(d,indent=2))
if __name__=='__main__':write(*map(lambda a:Path(a).resolve(),sys.argv[1:3]))

