from pathlib import Path
import subprocess as sp
def sub(s,old,new):
 assert s.count(old)==1,old
 return s.replace(old,new)
def patch(dst,repo,data):
 def get(k):
  q,=[(key,Path(p))for key,p in data['Replace'].items() if Path(key).name==k]
  return q[1].read_text('utf-8-sig')
 def put(k,z):
  key,=[key for key,p in data['Replace'].items() if Path(key).name==k]
  p=dst/k
  assert p.parent.resolve()==dst and not p.exists()
  p.write_text(z,encoding='utf8',newline='\n')
  sp.run(['gofmt','-w',str(p)],check=True)
  data['Replace'][key]=str(p)
 matcher=get('matcher.go')
 matcher+=r"""
// SEStaticHello admits only the built-in SNI matcher, optionally combined
// with literal ALPN values. No templated matching or third-party callbacks.
func (m *MatchTLS) SEStaticHello() (bool, bool) {
 if len(m.matchers)==1 {return m.SEStaticSNI(),false}
 if len(m.matchers)!=2 || m.logger.Core().Enabled(zap.DebugLevel) {return false,false}
 foundName,foundALPN := false,false
 for _, mm:=range m.matchers {
  switch mt:=mm.(type) {
  case *caddytls.MatchServerName:
   if mt==nil || len(*mt)==0 {return false,false}
   for _,v:=range *mt {if strings.ContainsAny(v,"{}\\") {return false,false}}
   foundName=true
  case *MatchALPN:
   if mt==nil || len(*mt)==0 {return false,false}
   for _,v:=range *mt {if v=="" || strings.ContainsAny(v,"{}\\") {return false,false}}
   foundALPN=true
  default:return false,false
  }
 }
 return foundName && foundALPN,foundALPN
}

// Use the same parser as the standard matcher when any rule needs ALPN.
func (m *MatchTLS) SEParseHello(buf []byte, alpn bool) (string, []string, bool) {
 if !alpn {name,ok:=m.SEParseSNI(buf); return name,nil,ok}
 raw:=singleClientHello(buf)
 if raw==nil {return "",nil,false}
 hello:=parseRawClientHello(raw)
 return hello.ServerName,hello.SupportedProtos,true
}

func (m *MatchTLS) SEMatchesHello(name string, protocols []string) bool {
 if len(m.matchers)==1 {return m.SEMatchesSNI(name)}
 for _,mm:=range m.matchers {
  switch mt:=mm.(type){
  case *caddytls.MatchServerName:
   if !mt.Match(&tls.ClientHelloInfo{ServerName:name}) {return false}
  case *MatchALPN:
   matched:=false
   for _,v:=range *mt {for _,p:=range protocols {if p==v {matched=true;break}}}
   if !matched {return false}
  default:return false
  }
 }
 return true
}
"""
 put('matcher.go',matcher)
 route=get('se_route.go')
 route=sub(route,'"go.uber.org/zap"','"go.uber.org/zap"\n "github.com/caddyserver/caddy/v2"')
 route=sub(route,"SEStaticSNI() bool\n\tSEParseSNI([]byte) (string, bool)\n\tSEMatchesSNI(string) bool","SEStaticHello() (bool,bool)\n SEParseHello([]byte,bool) (string,[]string,bool)\n SEMatchesHello(string,[]string) bool")
 route=sub(route,'handle NextHandler','handle NextHandler\n wantALPN bool')
 route=sub(route,'for _, r := range routes {',r"""for i, r := range routes {
 // Leave an unconditional final close on the ordinary path. It must
 // actually run on a miss, including a non-TLS or fragmented greeting.
 if i>0 && i==len(routes)-1 && len(r.matcherSets)==0 && len(r.handlers)==1 {
  if h,ok:=r.handlers[0].(caddy.Module); ok && h.CaddyModule().ID=="layer4.handlers.close" {
   table=append(table,seRoute{handle:r.handlers[0]})
   break
  }
 }""")
 route=sub(route,'if !ok || !m.SEStaticSNI() {','if !ok {return nil}\n eligible,alpn:=m.SEStaticHello()\n if !eligible {')
 route=sub(route,'table = append(table, seRoute{m, h})','table = append(table, seRoute{match:m,handle:h})\n table[0].wantALPN=table[0].wantALPN||alpn')
 route=sub(route,'name, complete := s.seTable[0].match.SEParseSNI(cx.buf)','name, protocols, complete := s.seTable[0].match.SEParseHello(cx.buf,s.seTable[0].wantALPN)')
 pos=route.index('cx.loan =')
 end=route.index('cx.Context =',pos)
 route=route[:pos]+"""for _, r := range s.seTable {
  if r.match==nil {return false,nil}
  if !r.match.SEMatchesHello(name,protocols) {continue}
  // Only release the prefix after committing to this route. The
  // fallback matcher takes full ownership on all earlier exits.
  cx.loan = &matchBufferLoan{owner: cx, value: pooled}
  defer cx.returnMatchBuffer()
  if err := cx.SetReadDeadline(time.Time{}); err != nil {return true,err}
  """+route[end:]
 idx=route.rindex("return true, nil")
 route=route[:idx]+"bufPool.Put(pooled)\n "+route[idx:]
 put('se_route.go',route)
