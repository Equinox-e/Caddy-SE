"""Move only dedicated event-loop threads to SCHED_BATCH, on explicit request."""
from pathlib import Path
import subprocess as sp,sys,hashlib
def patch(src):
 raw=src.read_bytes()
 assert hashlib.sha256(raw).hexdigest()=='52274a16a1352d15acf362d7f56cbd06d4c21996129c3d89ed3ceac288d7d9c4'
 code=raw.decode()
 def once(a,b):
  nonlocal code
  assert code.count(a)==1,(a,code.count(a))
  code=code.replace(a,b)
 mark='func (b *seBatch) run() {'
 once(mark,'''// An opt-in change for the thread that owns a busy Unix relay. Modes 9 and
// 13 opt out of an inherited batch policy only for this relay. No other
// goroutine may run on this OS thread while its policy is changed. The
// scheduler, nice value, affinity and CPU weight of Xray are untouched.
// Path selection is exact. Do not select all relays on an absent,
// relative, invalid, aliased or partially matching name.
func seRelayTune(mode string, path string, match string) bool {
 switch mode {
 case "1","3","9": return true
 case "5","7","13": return path==match && strings.HasPrefix(match,"/") && len(match)>1 && len(match)<108 && !strings.ContainsRune(match,0)
 }
 return false
}
type seRelayScheduling struct {
 want bool
 held bool
 failed bool
 ordinary bool
 original uintptr
}

func seSetRelayPolicy(policy uintptr) error {
 var param struct{prio int32}
 _,_,code:=syscall.RawSyscall(unix.SYS_SCHED_SETSCHEDULER,0,policy,uintptr(unsafe.Pointer(&param)))
 if code!=0{return code}
 return nil
}

func (s *seRelayScheduling) enter() {
 if !s.want||s.held||s.failed{return}
 runtime.LockOSThread()
 old,_,e:=syscall.RawSyscall(unix.SYS_SCHED_GETSCHEDULER,0,0,0)
 from,to:=uintptr(0) /* SCHED_OTHER */,uintptr(unix.SCHED_BATCH)
 if s.ordinary {from,to=to,from}
 if e!=0||old!=from||seSetRelayPolicy(to)!=nil{
  runtime.UnlockOSThread()
  s.failed=true
  return
 }
 s.original=old
 s.held=true
}

func(s *seRelayScheduling) leave(l *zap.Logger){
 if !s.held{return}
 if e:=seSetRelayPolicy(s.original);e!=nil{
  // Do not return a thread with an altered policy to the Go scheduler.
  // Leave it locked until the next attempt or goroutine exit.
  if !s.failed{l.Error("cannot restore Unix relay scheduler",zap.Error(e))}
  s.failed=true
  return
 }
 s.held=false
 runtime.UnlockOSThread()
}
'''+mark)
 once('defer close(b.done)','''defer close(b.done)
 mode:=os.Getenv("CADDY_SE_EXPERIMENT_EVENT_BATCH")
 scheduling:=seRelayScheduling{want:seRelayTune(mode,b.path,os.Getenv("CADDY_SE_EXPERIMENT_BATCH_PATH")),ordinary:mode=="9"||mode=="13"}
 defer scheduling.leave(b.log)''')
 once('if idle {\n\t\t\t<-b.signal','if idle {\n   scheduling.leave(b.log)\n\t\t\t<-b.signal')
 once('r := C.se_pump(', 'scheduling.enter()\n  r := C.se_pump(')
 assert __debug__
 src.write_bytes(sp.check_output(['gofmt'],input=code.encode()))
if __name__=='__main__':patch(Path(sys.argv[1]))
