"""Caddy SE experiment. Write a private Go overlay, never alter the SDK."""
from pathlib import Path
import hashlib,sys,json,subprocess
if not __debug__:raise SystemExit("Python assertions required")
ref,out=[Path(x).resolve() for x in sys.argv[1:3]]
flavor=sys.argv[3] if len(sys.argv)>3 else 'bell'
assert not out.exists() and flavor in ('bell','chime')
go=subprocess.check_output(['go','env','GOROOT','GOVERSION','GOOS','GOARCH'],encoding='utf-8').splitlines()
assert go[1:]==['go1.27.2','linux','amd64']
src=Path(go[0])/'src/runtime/proc.go'
assert hashlib.sha256(src.read_bytes()).hexdigest()=='40d15ce858cf058cff92606001a29ee1689db88c121a2f0c283163a0d64a7375'
s=src.read_text("utf-8")
old='\t\tusleep(delay)\n\n\t\t// sysmon should not enter deep sleep'
assert s.count(old)==1
floor={'bell':500,'chime':1000}[flavor]
def edit(a,b):
 global s
 assert s.count(a)==1,a
 s=s.replace(a,b)
edit('\tdelay := uint32(0)\n\n\tfor {','\tdelay := uint32(0)\n\tdeferCheck := false\n\n\tfor {')
edit(old,'''        // A brief, cancellable wait on a single-CPU process only. An
        // entering system call can interrupt the wait using the normal
        // runtime notification. Recheck the queues under the scheduler
        // lock before arming the note. Use the same clear protocol as
        // the adjacent deep-sleep path. Do not retain P pointers.
        shortWait := false
        if deferCheck && delay < '''+str(floor)+''' {
            lock(&sched.lock)
            if gomaxprocs == 1 && !sched.gcwaiting.Load() && sched.runq.empty() && runqempty(allp[0]) {
                sched.sysmonwait.Store(true)
                shortWait = true
            }
            unlock(&sched.lock)
        }
        if shortWait {
            notetsleep(&sched.sysmonnote, '''+str(floor)+'''*1000)
            lock(&sched.lock)
            sched.sysmonwait.Store(false)
            noteclear(&sched.sysmonnote)
            unlock(&sched.lock)
        } else {
            usleep(delay)
        }

        // sysmon should not enter deep sleep''')
edit('if retake(now) != 0 {','if retake(now, &deferCheck) != 0 {')
edit('func retake(now int64) uint32 {','''func retake(now int64, deferCheck *bool) uint32 {
    *deferCheck = false''')
edit('\t\tpd := &pp.sysmontick\n\t\tsysretake := false',
     '''        single := numCPUStartup == 1 && len(allp) == 1
        pd := &pp.sysmontick
        sysretake := false''')
edit('''        // Not in a syscall, or something changed out from under us.
'''.lstrip(),'''// Not in a syscall, or something changed out from under us.
            if single && !sysretake && runqempty(pp) {
                *deferCheck = true
            }
''')
out.mkdir()
dest=out/src.name
dest.write_bytes(s.encode())
subprocess.run(['gofmt','-w',dest],check=True)
for k in ('overlay','test'):
    p=k+'.json'
    data=json.loads((ref/p).read_text('utf-8'))
    assert str(src) not in data['Replace']
    data['Replace'][str(src)]=str(dest)
    (out/p).write_text(json.dumps(data,indent=2))

