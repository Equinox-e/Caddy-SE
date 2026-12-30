"""Opt-in policy for the dedicated single-threaded engine, inherited at startup."""
def web_policy(code):
 def change(a,b):
  nonlocal code
  assert code.count(a)==1,(a,code.count(a))
  code=code.replace(a,b)
 change('"syscall"','"syscall"\n "runtime"')
 original='return C.start_engine(v[0], v[1], v[2], v[3], v[4], v[5], v[6])'
 change(original,'''switch os.Getenv("CADDY_SE_EXPERIMENT_EVENT_BATCH") {
 case "2","3","7":
    // The Rust engine spawns its thread synchronously. Create it from an
    // isolated, locked goroutine and restore the caller's class before
    // returning the thread to Go. The caller owns v up to the reply.
    result:=make(chan *C.Engine,1)
    go func() {
       runtime.LockOSThread()
       old,_,e:=syscall.RawSyscall(unix.SYS_SCHED_GETSCHEDULER,0,0,0)
       var p struct{prio int32}
       var applied bool
       if e==0 && old==0 {
          _,_,e=syscall.RawSyscall(unix.SYS_SCHED_SETSCHEDULER,0,unix.SCHED_BATCH,uintptr(unsafe.Pointer(&p)))
          applied=e==0
       }
       engine:=C.start_engine(v[0], v[1], v[2], v[3], v[4], v[5], v[6])
       if applied {
          _,_,e=syscall.RawSyscall(unix.SYS_SCHED_SETSCHEDULER,0,old,uintptr(unsafe.Pointer(&p)))
       }
       // On restoration failure the helper exits with the thread still
       // locked, so the runtime retires that thread instead of reusing it.
       if !applied || e==0 {runtime.UnlockOSThread()}
       result<-engine
    }()
    return <-result
 default:
    '''+original+'''
 }''')
 return code
