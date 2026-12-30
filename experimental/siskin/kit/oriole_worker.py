"""Share only a ready-list and scratch block between two provisioned L4 routes."""
from pathlib import Path
import hashlib,subprocess as sp,sys
def one(s,a,b):
 assert s.count(a)==1,(a[:64],s.count(a))
 return s.replace(a,b)
def emit(p,s):
 assert not p.is_symlink()
 b=sp.check_output(['gofmt'],input=s.encode())
 if p.exists():assert p.read_bytes()==b
 else:
  with p.open('xb') as f:f.write(b)
def attach(route,origin,dst):
 assert hashlib.sha256(route.read_bytes()).hexdigest()=='0d40fe1e78c8e0a57ccb891e31f5ec322070dac2c0c5019e30649f2730ffd1ed'
 assert hashlib.sha256(origin.read_bytes()).hexdigest()=='1195bb60f94e3c7629d1b9968c46c8aecc41bd3969168d18bf1658f9f4c2b380'
 r=one(route.read_text('utf-8-sig'),'\treturn table\n',r'''
    // This point is reached before the listener is published, and only
    // after every route passed the static SNI/terminal eligibility checks.
    // A worker belongs to this server and this configuration generation.
    type relay interface {
        SECanPairRelay() bool
        SEPairRelayDuringProvision(NextHandler) bool
    }
    var candidate relay
    for _,r:=range table {
        h,ok:=r.handle.(relay)
        if !ok||!h.SECanPairRelay(){continue}
        if candidate!=nil&&candidate.SEPairRelayDuringProvision(r.handle) {
            candidate=nil
        }else{
            candidate=h
        }
    }
    return table
''')
 emit(dst/'se_route.go',r)
 s=origin.read_text('utf-8-sig')
 s=one(s,'\tpath          string\n','''    path          string
    log           *zap.Logger
    retired       bool // protected by the shared worker's mu
    *seRelayCore
}

// Event tokens and cell ownership are global to this one worker, never
// generated independently by the two producers. The original TCP endpoint,
// Unix path, logging context and peer accounting stay with each flow.
type seRelayCore struct {
    owners        int
''')
 s=one(s,'\tlog           *zap.Logger\n\tdone','\tdone')
 s=one(s,'\ttarget    *peer\n','\ttarget    *peer\n    log *zap.Logger\n')
 s=one(s,'ep: ep, signal: make(chan struct{}, 1), log: log, path: path, conns: make(map[uint64]*seFlow), done: make(chan struct{})}', '''log: log, path:path,
       seRelayCore:&seRelayCore{owners:1, ep: ep, signal:make(chan struct{},1), conns: make(map[uint64]*seFlow), done: make(chan struct{})}}''')
 s=one(s,'// Bound the number of threads',r'''
// Only for static Unix stream terminals on a single Go P. A configured
// per-thread policy must retain its own worker, even for an unknown mode.
func (h *Handler) SECanPairRelay() bool {
    if h==nil||h.batch==nil||runtime.GOMAXPROCS(0)!=1 ||
     os.Getenv("CADDY_SE_EXPERIMENT_SEPARATE_RELAYS")!="" ||
     os.Getenv("CADDY_SE_EXPERIMENT_EVENT_BATCH")!="" ||
     os.Getenv("CADDY_SE_EXPERIMENT_BATCH_PATH")!="" { return false }
    b:=h.batch
    b.mu.Lock()
    defer b.mu.Unlock()
    return b.canPairLocked()
}

func (b *seBatch) canPairLocked()bool{
    return !b.closed&&!b.retired&&b.owners==1&&!b.dedicated&&b.serial==0&&len(b.conns)==0&&b.cells==nil
}

// Called serially by layer4.Provision, never by Handle or Cleanup. In the
// absence of a match, every handler keeps its ordinary isolated worker.
func (h *Handler) SEPairRelayDuringProvision(v layer4.NextHandler) bool {
    next,ok:=v.(*Handler)
    if !ok||h==next||!h.SECanPairRelay()||!next.SECanPairRelay(){return false}
    a,old:=h.batch,next.batch
    if a.seRelayCore==old.seRelayCore||a.path==old.path ||
       a.compactHeader!=old.compactHeader {return false}
    a.mu.Lock()
    defer a.mu.Unlock()
    old.mu.Lock()
    defer old.mu.Unlock()
    if !a.canPairLocked()||!old.canPairLocked(){return false}
    // Drop the second empty worker before any admissions. The replacement
    // keeps its own destination. Only the epoll state and scratch are shared.
    old.retired=true
    old.owners=0
    old.closed=true
    old.notify()
    a.owners++
    next.batch=&seBatch{compactHeader:old.compactHeader,path:old.path,log:old.log,seRelayCore:a.seRelayCore}
    return true
}

// Bound the number of threads''')
 s=one(s,'if b.closed || b.serial ==','if b.retired || b.closed || b.serial ==')
 s=one(s,'f := &seFlow{target: target, down: fd, up: up}','f := &seFlow{target: target, down: fd, up: up,log:b.log}')
 s=one(s,'''if b.closed {
		return
	}
	b.closed = true''','''if b.retired || b.closed {
        return
    }
    b.retired = true
    b.owners--
    if b.owners != 0 {return}
    b.closed = true''')
 s=one(s,'block[:seRelayNormal], b.log)','block[:seRelayNormal], f.log)')
 s=one(s,'[2]int{f.up, f.down}[i], fail, b.log)','[2]int{f.up, f.down}[i], fail, f.log)')
 s=one(s,'b.log.Error("Unix relay", zap.Error(problem))','f.log.Error("Unix relay", zap.Error(problem))')
 # Do not change any C, event mask or wire logic.
 assert s[:s.index('import "C"')]==origin.read_text('utf-8-sig').split('import "C"')[0]
 # A worker may retain one enlarged partial write across both directions.
 # All other reads return to the original limit until that flow completes.
 s=one(s,'size_t length, size_t normal) {','size_t length, size_t reply) {')
 s=one(s,'''            // Grow only the ready client-to-Unix read. No low-water mark,
            // timer, extra poll or second read on an empty socket.
            size_t limit = key&1 ? normal : length;''','''            // The caller supplies independent ceilings for each direction.
            // One nonblocking read per ready event. Never wait for more data.
            size_t limit = key&1 ? reply : length;''')
 s=one(s,'type seBurstBudget struct {', '''// Only a combined single-core worker defaults to the larger reply
// block. The ordinary per-route worker keeps its original footprint.
func seReplyLimit(setting string, shared bool) int {
 if setting==""&&shared{return max(seRelayNormal,64<<10)}
 return seBurstLimit(setting)
}

type seBurstBudget struct {
 reply int
 heldSide int''')
 s=one(s,'func (g *seBurstBudget) release(f *seFlow, remove bool) {','''func (g *seBurstBudget) readSide(side int) int {
 if side==0{return g.readSize()}
 if g.owner!=nil{return seRelayNormal}
 return max(seRelayNormal,g.reply)
}

func (g *seBurstBudget) release(f *seFlow, remove bool) {''')
 s=one(s,'if g.owner == f && (remove || f.pending[0] == nil) {','''if g.owner == f && (remove || f.pending[g.heldSide] == nil) {
  g.heldSide=0''')
 s=one(s,'''if len(rest) > seRelayNormal {
		if side != 0 || len(rest) > g.limit || g.owner != nil {
			return io.ErrShortWrite
		}
		g.owner = f
	}''','''if side<0||side>1||f.pending[side]!=nil||len(rest)>g.readSide(side) {
 return io.ErrShortWrite
 }
 if len(rest)>seRelayNormal {
 g.heldSide=side
 g.owner=f
 }''')
 s=one(s,'''		idle := len(b.conns) == 0''','''        shared := b.owners==2
        idle := len(b.conns) == 0''')
 s=one(s,'block = make([]byte, guard.limit)','''guard.reply=seReplyLimit(os.Getenv("CADDY_SE_EXPERIMENT_RETURN_KIB"),shared)
            block = make([]byte,max(guard.limit,guard.reply))''')
 s=one(s,'C.size_t(guard.readSize()), C.size_t(seRelayNormal)','C.size_t(guard.readSize()), C.size_t(guard.readSide(1))')
 s=one(s,'int(r.count) > guard.readSize()','int(r.count) > guard.readSide(i)')
 assert s.count('guard.readSide(')==2 and s.count('k=recv(src,buf,limit,MSG_DONTWAIT)')==1
 s=sp.check_output(['gofmt'],input=s.encode())
 assert hashlib.sha256(s).hexdigest()=='c97704e0b450ee5f29df35f8cce8c71728a84f299fe8ba73360efbddea12eec8'
 s=s.decode()
 s=one(s,"#include <sys/socket.h>","#include <sys/socket.h>\n#include <sys/syscall.h>\n#include <time.h>\n#include <unistd.h>")
 s=one(s,"    uint32_t half;","    uint32_t half;\n    uint32_t history;")
 s=one(s,"    slot->half=0;","    slot->half=0;\n    slot->history=UINT32_C(0x40000000);")
 s=one(s,"static se_result se_pump(",r'''_Static_assert(sizeof(se_cell)==24,"cache size must stay fixed");
// Forwarding depends only on readiness, counts and per-connection history.
// The first two bits store hints. The others measure elapsed microseconds
// modulo 2^30. A wrap only changes whether we perform one readiness check.
#define SE_ARMED UINT32_C(0x80000000)
#define SE_START UINT32_C(0x40000000)
#define SE_TIME  UINT32_C(0x3fffffff)
static int se_classify(se_cell *s, size_t count, int quiet, uint32_t now, int policy) {
    uint32_t prev=s->history, stamp=prev & SE_TIME;
    uint32_t t=now & SE_TIME;
    if (t==0) t=1;
    if (count < 4096) {
        s->history=prev & (SE_ARMED|SE_START);
        return 0;
    }
    int near=stamp && ((t-stamp) & SE_TIME) <= 1000;
    // A continuation probe is restricted to a previously classified
    // input in this same burst. A larger read cannot start a burst.
    // After a miss the existing probe path disarms this branch.
    if ((policy & 4) && near) {
        int trained=(prev & SE_ARMED)!=0;
        if (count>=12288) {
            s->history=(trained || (policy & 2)) ? SE_ARMED|t : 0;
            return quiet && trained && (policy & 8) && count<20480;
        }
        s->history=SE_ARMED|t;
        return quiet && trained;
    }
    if (count >= 12288) {
        // A larger read can also be the continuation of an earlier
        // medium read. Never wait on this larger read itself.
        s->history=near && (policy&2) ? SE_ARMED : 0;
        return 0;
    }
    if (near) {
        s->history=SE_ARMED | t;
        return 0;
    }
    int trained=(prev&SE_ARMED)!=0;
    int first=(prev&SE_START) && (policy&1);
    // The optional first hint expires even if the worker has other work.
    s->history=t | (trained ? SE_ARMED : 0);
    return quiet && (trained||first);
}
static int se_candidate(se_cell *s, size_t count, int quiet, uint32_t now) {
    return se_classify(s,count,quiet,now,0);
}

static int se_adjacent(int ep, se_cell *cell, uint64_t key, int src, int quiet,
                       unsigned char *buf, size_t limit, ssize_t *count, int budget, int policy) {
#if defined(SYS_epoll_pwait2)
    // All registrations here are level triggered. Any other ready event
    // cancels the lookahead and stays ready for the outer loop. A zero
    // timeout (mode 1) only inspects the current ready list. No spinning.
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC,&ts)) return 0;
    uint32_t now=(uint32_t)ts.tv_sec*UINT32_C(1000000)+(uint32_t)(ts.tv_nsec/1000);
    size_t k=(size_t)*count;
    if (!se_classify(cell,k,quiet,now,policy) || limit-k < 12288) return 0;
    struct timespec delay={.tv_sec=0,.tv_nsec=budget==1 ? 0 : budget*1000};
    struct epoll_event extra[2];
    long r=syscall(SYS_epoll_pwait2,ep,extra,2,&delay,NULL,8);
    if (r!=1 || extra[0].data.u64!=key || extra[0].events!=EPOLLIN) {
        cell->history &= ~SE_ARMED; // require new evidence after a miss
        return 0;
    }
    ssize_t m=recv(src,buf+k,limit-k,MSG_DONTWAIT);
    if (m>0) {
        *count+=m;
        cell->history |= SE_ARMED;
        return 0;
    }
    // The prefix still belongs to this flow. Report a consumed terminal
    // condition only after the prefix and any pending tail have drained.
    if (m==0) return -1;
    return errno==EAGAIN || errno==EINTR ? 0 : errno;
#else
    return 0;
#endif
}

static se_result se_pump(''')
 s=one(s,"size_t length, size_t reply) {","size_t length, size_t reply, int budget, int policy) {")
 s=one(s,"// One nonblocking read per ready event. Never wait for more data.","// No extra reads unless the optional client probe is armed.")
 s=one(s,"            ssize_t sent;\n","            int last=0;\n            if (budget && side==1 && !cell->half && events[j].events==EPOLLIN)\n                last=se_adjacent(ep,cell,key,src,n==1,buf,limit,&k,budget,policy);\n            ssize_t sent;\n")
 s=one(s,"            if (sent==k) continue;","            if (sent==k) {\n                if (last)\n                    return (se_result){.code=SE_INPUT,.key=key,.failure=last>0 ? last : 0};\n                continue;\n            }")
 s=one(s,".code=SE_SHORT,.key=key,.count",".code=SE_SHORT,.key=key,.failure=last,.count")
 s=one(s,"\teof       [2]bool\n","\teof       [2]bool\n\tafterInput int32 // -1 for EOF, positive for errno after a queued upload\n")
 s=one(s,"func (f *seFlow) step(",r'''// Only eligible shared, one-core Unix relays use a readiness check.
 // 0 (and all unrecognized values) explicitly opt out.
func seAdjacentBudget(value string, paired bool) int {
    if !paired { return 0 }
    switch value {
    case "1": return 1 // a ready-list probe, no timer
    case "", "35": return 35
    case "60": return 60
    }
    return 0
}

// The state helper is intentionally free of clocks and syscalls for tests.
func seAdjacentStep(prev uint32, count int, quiet bool, now uint32) (uint32,bool) {
    var c C.se_cell
    c.history=C.uint32_t(prev)
    q:=C.int(0)
    if quiet { q=1 }
    yes:=C.se_candidate(&c,C.size_t(count),q,C.uint32_t(now))
    return uint32(c.history),yes!=0
}

func (f *seFlow) afterUpload(fd int, log *zap.Logger) {
    if f.afterInput==0 { return }
    code:=f.afterInput
    f.afterInput=0
    var e error
    if code>0 { e=syscall.Errno(code) }
    f.stop(0,fd,e,log)
}

func seAdjacentPolicy(v string, paired bool) int {
    if !paired {return 0}
    switch v {
    case "1": return 1
    case "2": return 2
    case "3": return 3
    case "4": return 4
    case "6": return 6
    case "14": return 14
    }
    return 0
}

func sePolicyStep(prev uint32,count int,quiet bool,now uint32, policy int) (uint32,bool) {
    var c C.se_cell
    c.history=C.uint32_t(prev)
    q:=C.int(0);if quiet {q=1}
    yes:=C.se_classify(&c,C.size_t(count),q,C.uint32_t(now),C.int(policy))
    return uint32(c.history),yes!=0
}

func (f *seFlow) step(''')
 s=one(s,"\t\t\tf.pending[j] = nil\n","\t\t\tf.pending[j] = nil\n\t\t\tif j==0 { f.afterUpload(fd[i],log) }\n")
 s=one(s,"\tvar block []byte\n","\tvar block []byte\n\tvar probe,policy C.int\n")
 s=one(s,"guard.reply = seReplyLimit(os.Getenv","probe=C.int(seAdjacentBudget(os.Getenv(\"CADDY_SE_EXPERIMENT_ADJACENT_US\"),shared))\n\t\t\tpolicy=C.int(seAdjacentPolicy(os.Getenv(\"CADDY_SE_EXPERIMENT_UPLOAD_HINT\"),shared))\n\t\t\tguard.reply = seReplyLimit(os.Getenv")
 s=one(s,"C.size_t(guard.readSide(1)))","C.size_t(guard.readSide(1)),probe,policy)")
 s=one(s,"if r.failure != 0 {","if r.failure > 0 {")
 s=one(s,"problem = guard.keep(f, i, block[int(r.sent):int(r.count)])","if r.failure!=0 {\n                    if i!=0 || f.afterInput!=0 || r.failure < -1 { problem=io.ErrUnexpectedEOF;break }\n                    f.afterInput=int32(r.failure)\n                }\n                problem = guard.keep(f, i, block[int(r.sent):int(r.count)])")
 emit(dst/'se_batch_linux.go',s)
if __name__=='__main__':attach(*[Path(t).resolve()for t in sys.argv[1:4]])
