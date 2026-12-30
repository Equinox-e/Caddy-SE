from pathlib import Path
import sys,json
d,root,orig=map(Path,sys.argv[1:4])
d.mkdir(exist_ok=True)
o=json.loads((orig/'overlay.json').read_text())
def change(f,r,add=''):
 p=root/f
 s=p.read_text() if p.exists() else ''
 for a,b in r:
  assert s.count(a)==1,(p,a,s.count(a))
  s=s.replace(a,b)
 out=d/p.name
 assert str(p) not in o['Replace']
 out.write_bytes((s+add).encode())
 o["Replace"][str(p)]=str(out)
change("caddy-l4/layer4/connection.go",[
('matching     bool','matching     bool\n\tseEligible, seDetached bool'),
('buf          []byte // stores matching data','buf          []byte // stores matching data\n\tloan *matchBufferLoan'),
('func (cx *Connection) Wrap(conn net.Conn) *Connection {','func (cx *Connection) Wrap(conn net.Conn) *Connection {\n\tcx.keepMatchBuffer()'),
('return cx.MatchingBytes()','return cx.buf[cx.offset:]'),
('func (cx *Connection) MatchingBytes() []byte {','func (cx *Connection) MatchingBytes() []byte {\n\tcx.keepMatchBuffer()')],'''
// The ticket is issued only for a top-level raw TCP route. This excludes
// wrapped streams, arbitrary matchers, nested handlers and debug observers.
func (cx *Connection) SECanDelegate() bool {
 return cx.seEligible && !cx.seDetached && cx.loan!=nil && cx.loan.owner==cx && !cx.loan.shared && !cx.matching && !cx.isPacketConn && !cx.kernelPeekMode
}
func (cx *Connection) SEDelegated(){cx.seDetached=true}

// A dedicated server can recycle a private TCP match buffer after a
// successful handoff. Wrapping or exposing a general byte view makes the
// original end-of-handler lifetime necessary. FrozenTCPPrefix, in contrast,
// has a synchronous, non-retaining contract.
type matchBufferLoan struct {
 owner *Connection
 value any
 shared bool
}

func (cx *Connection) keepMatchBuffer() {
 if loan:=cx.loan;loan!=nil && !loan.shared{
  loan.shared=true
 }
}

func (cx *Connection) returnMatchBuffer() {
 if loan:=cx.loan;loan!=nil && loan.owner==cx {
  cx.loan=nil
  cx.buf=nil
  bufPool.Put(loan.value)
 }
}
''')
change("caddy-l4/layer4/server.go",[
('compiledRoute Handler','compiledRoute Handler\n\tseExclusive bool'),
('s.compiledRoute = s.Routes.Compile','s.seExclusive=s.Routes.exclusiveMatches()\n s.compiledRoute = s.Routes.Compile'),
('defer func() { _ = conn.Close() }()','var cx *Connection\n defer func(){if cx==nil || !cx.seDetached {_=conn.Close()}}()'),
('err := s.compiledRoute.Handle(cx)','err := s.compiledRoute.Handle(cx)\n if cx.seDetached{return}'),
('''buf := bufPool.Get().([]byte)
	buf = buf[:0]
	defer bufPool.Put(buf)

	cx := WrapConnection(conn, buf, s.logger)''','''pooled := bufPool.Get()
	cx = WrapConnection(conn, pooled.([]byte)[:0], s.logger)
	if _,ok:=conn.(*net.TCPConn); earlyMatchRelease && ok {
		cx.seEligible=s.seExclusive && !s.logger.Core().Enabled(zap.DebugLevel)
        cx.loan = &matchBufferLoan{owner:cx,value:pooled}
		defer cx.returnMatchBuffer()
	} else {
		defer bufPool.Put(pooled)
	}''')])
change("caddy-l4/layer4/prefetched_stream_linux.go",[
('// WritePrefetchedStream forwards', 'const earlyMatchRelease = true\n\n// WritePrefetchedStream forwards'),
('pending := cx.MatchingBytes()','pending := cx.buf[cx.offset:]'),
('cx.buf = cx.buf[:0]','''cx.buf = cx.buf[:0]
		// io.Writer must not retain pending after Write returns.
		if err==nil && cx.loan!=nil && !cx.loan.shared {
			cx.returnMatchBuffer()
		}''')])
change("caddy-l4/layer4/match_release_default.go",[],'''//go:build !linux || !se_ready

package layer4

const earlyMatchRelease = false
''')
change("caddy-l4/layer4/routes.go",[
('resume, proceed, err := route.dispatch(cx)','''if cx.seEligible {
     cx.seEligible=false
     if len(route.handlers)==1{
       _,cx.seEligible=route.handlers[0].(interface{ SEStreamTerminal() })
     }
    }
    resume, proceed, err := route.dispatch(cx)
    cx.seEligible=false''')],'''
func(routes RouteList) exclusiveMatches() bool{
 if routes.NeedsUnreadTCP(){return false}
 for _,r:=range routes{
  for _,set:=range r.matcherSets{
   for _,m:=range set{
    t,ok:=m.(interface{ SEExclusiveMatch()bool })
    if !ok||!t.SEExclusiveMatch(){return false}
   }
  }
 }
 return true
}
''')
change("caddy-l4/modules/l4tls/matcher.go",[],'''
func (m *MatchTLS) SEExclusiveMatch() bool{
 if len(m.matchers)!=1{return false}
 v,ok:=m.matchers[0].(*caddytls.MatchServerName)
 return ok && v!=nil
}
''')
change("caddy-l4/modules/l4proxy/proxy.go",[
('kernelBidir     *kernelReplyEngine','kernelBidir     *kernelReplyEngine\n\tstreams *streamLoop'),
('h.kernelBidir = engine\n\t}\n\treturn nil','''h.kernelBidir = engine
    }
    if !h.NeedsUnreadTCP() && len(h.Upstreams)==1 && len(h.Upstreams[0].Dial)==1 && h.Upstreams[0].TLS==nil && strings.HasPrefix(h.Upstreams[0].Dial[0],"unix/") && !h.logger.Core().Enabled(zap.DebugLevel){
     if _,ok:=h.LoadBalancing.SelectionPolicy.(*RandomSelection);ok{
      var e error
      h.streams,e=newStreamLoop(h.logger)
      if e!=nil{h.logger.Warn("using the regular stream relay",zap.Error(e))}
     }
    }
    return nil'''),
('defer upstream.closePeers(upConns)','if h.streams!=nil && h.delegate(down,upstream,upConns){return nil}\n defer upstream.closePeers(upConns)'),
('func (h *Handler) Cleanup() error {','func (h *Handler) Cleanup() error {\n if h.streams!=nil {h.streams.drain()}')])
change("caddy-l4/modules/l4proxy/stream_loop_linux.go",[],(Path(__file__).parent/'mux-fresh.go').read_text(encoding="utf-8"))
change("caddy-l4/modules/l4proxy/stream_loop_other.go",[],(Path(__file__).parent/'mux-other.go').read_text(encoding="utf-8"))
import subprocess
subprocess.run(['gofmt','-w',*map(str,d.glob('*.go'))],check=True)
(d/'overlay.json').write_text(json.dumps(o))
test=root/'caddy-l4/layer4/gate_loan_linux_test.go'
assert not test.exists()
o['Replace'][str(test)]=str(Path(__file__).parent/'gate-loan_test.go')
for pkg,n in [('modules/l4proxy','loop'),('layer4','route')]:
 test=root/('caddy-l4/'+pkg+'/mux_'+n+'_linux_test.go')
 assert not test.exists()
 o['Replace'][str(test)]=str(Path(__file__).parent/('mux-'+n+'_test.go'))
test=root/'caddy-l4/modules/l4proxy/mux_partial_linux_test.go'
assert not test.exists()
o['Replace'][str(test)]=str(Path(__file__).parent/'mux-partial_test.go')
(d/'test.json').write_text(json.dumps(o))

