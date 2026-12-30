from pathlib import Path
import subprocess as sp,sys
from admit import change as sub
here=Path(__file__).parent.resolve()
def add(s,p,d):
 root=Path(sp.check_output(['go','env','GOROOT']).decode().strip()).resolve()/'src/net'
 def overlay(path,name,body):
  f=d/name
  f.write_bytes(body.encode())
  sp.run(['gofmt','-w',f],check=True)
  p[str(path)]=str(f)
 overlay(root/'se_observe_linux.go','se_observe_linux.go',(here/'timing.go.txt').read_text('utf-8-sig'))
 f=root/'fd_posix.go'
 a=sub(f.read_text(),'type netFD struct {','type netFD struct {\n seAt int64')
 a=sub(a,'nn, err = fd.pfd.Write(p)','nn, err = fd.pfd.Write(p)\n if nn>0 {fd.seFirstOut()}')
 overlay(f,'fd_posix.go',a)
 f=root/'fd_unix.go'
 a=sub(f.read_text(),'netfd = newFD(d, fd.family, fd.sotype, fd.net)','t0:=SETime()\n netfd = newFD(d, fd.family, fd.sotype, fd.net)')
 a=sub(a,'netfd.setAddr(netfd.addrFunc()(lsa), netfd.addrFunc()(rsa))','''netfd.setAddr(netfd.addrFunc()(lsa),netfd.addrFunc()(rsa))
 if fd.family==syscall.AF_UNIX{SEObservation(1,t0);netfd.seAt=t0}else{SEObservation(0,t0)}''')
 overlay(f,'fd_unix.go',a)
 f=root/'tcpsock.go'
 a=sub(f.read_text(),'\tsetNoDelay(fd, true)','\tsetAt:=SETime()\n setNoDelay(fd,true)\n defer SEObservation(2,setAt)')
 overlay(f,'tcpsock.go',a)
 f=root/'http/server.go'
 a=sub(f.read_text(),'"errors"','"errors"\n "syscall"')
 a=sub(a,'err = handshaker.HandshakeContext(ctx)','''t0:=net.SETime()
 err=handshaker.HandshakeContext(ctx)
 if c.rwc.LocalAddr().Network()=="unix" {if err==nil{ net.SEObservation(22,t0) }else{
   net.SEObservation(23,t0)
   code:=31
   switch {
   case errors.Is(err,io.EOF):code=25
   case errors.Is(err,io.ErrUnexpectedEOF):code=26
   case errors.Is(err,syscall.ECONNRESET):code=27
   case errors.Is(err,syscall.EPIPE):code=28
   case errors.Is(err,net.ErrClosed),errors.Is(err,context.Canceled):code=29
   case errors.Is(err,context.DeadlineExceeded),errors.Is(err,syscall.ETIMEDOUT):code=30
   }
   net.SEObservation(code,t0)
 }}''')
 overlay(f,'httpserver.go',a)
 k,=[k for k in p if Path(k).name=='server.go' and Path(k).parent.name=='layer4']
 a=sub(Path(p[k]).read_text(),'go s.handle(conn)','''go func(c net.Conn,t int64) {net.SEObservation(3,t);s.handle(c)}(conn,net.SETime())''')
 overlay(k,'server.go',a)
 k,=[k for k in p if Path(k).name=='se_route.go']
 a=sub(Path(p[k]).read_text(),'"os"','"net"\n "os"')
 a=sub(a,'if err := cx.prefetch();','preAt:=net.SETime()\n if err := cx.prefetch();')
 a=sub(a,'name, complete :=','net.SEObservation(4,preAt)\n matchAt:=net.SETime()\n name, complete :=')
 a=sub(a,'return true, r.handle.Handle(cx, nopHandler{})','net.SEObservation(5,matchAt)\n return true, r.handle.Handle(cx, nopHandler{})')
 overlay(k,'se_route.go',a)
 s=sub(s,'if !cx.SECanDelegate() {','entered:=net.SETime()\n if !cx.SECanDelegate() {')
 s=sub(s,'used, e := b.open','net.SEObservation(6,entered)\n used, e := b.open')
 s=sub(s,'r, e := down.SyscallConn()','acquire:=net.SETime()\n r, e := down.SyscallConn()')
 s=sub(s,'if b.closed || b.serial ==','net.SEObservation(7,acquire)\n dupAt:=net.SETime()\n if b.closed || b.serial ==')
 s=sub(s,'committed := false','net.SEObservation(8,dupAt)\n dialAt:=net.SETime()\n committed := false')
 s=sub(s,'f := &seFlow{target:','net.SEObservation(9,dialAt)\n f := &seFlow{target:')
 s=sub(s,'f.pending[0], e = seFirst(up, h, p)','''firstAt:=net.SETime()
 f.pending[0],e=seFirst(up,h,p)
 net.SEObservation(10,firstAt)
 syncAt:=net.SETime()''')
 s=sub(s,'committed = true','net.SEObservation(11,syncAt)\n closeAt:=net.SETime()\n committed=true')
 s=sub(s,'b.conns[f.id] = f','''b.conns[f.id]=f
 net.SEObservation(12,closeAt)
 publishAt:=net.SETime()''')
 s=sub(s,'b.notify()\n\t}\n\treturn true, nil','b.notify()\n }\n net.SEObservation(13,publishAt)\n net.SEObservation(24,acquire)\n return true,nil')
 s=sub(s,'if r.code == C.SE_WAIT {','net.SEObservation(int(r.code)+16,0)\n if r.code == C.SE_WAIT {')
 s=sub(s,'id, i := uint64(r.key)>>1, int(r.key&1)','goAt:=net.SETime()\n id, i := uint64(r.key)>>1, int(r.key&1)')
 s=sub(s,'more, problem = f.step(ep, f.down, i, uint32(r.events), block[:], b.log)','''net.SEObservation(14,goAt)
 stepAt:=net.SETime()
 more, problem = f.step(ep, f.down, i, uint32(r.events), block[:], b.log)
 net.SEObservation(15,stepAt)''')
 return s

