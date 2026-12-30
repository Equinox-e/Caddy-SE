"""Compile eligible top-level TLS SNI routes once, without changing ordinary routes."""
import json,sys,subprocess
from pathlib import Path
src,ref,out=map(lambda p:Path(p).resolve(),sys.argv[1:4])
out.mkdir()
here=Path(__file__).parent
overlay=json.loads((ref/'overlay.json').read_text())
changes={}
def edit(path,edits,tail=''):
    p=src/path
    old=Path(overlay['Replace'].get(str(p),p))
    s=old.read_text(encoding="utf-8") if old.exists() else ''
    for a,b in edits:
        assert s.count(a)==1,(p,a)
        s=s.replace(a,b)
    f=out/p.name
    assert not f.exists()
    f.write_bytes((s+tail).encode())
    changes[str(p)]=str(f)

edit('caddy-l4/layer4/server.go',[
    ('seExclusive   bool','seExclusive   bool\n seTable []seRoute'),
    ('s.seExclusive = s.Routes.exclusiveMatches()', '''s.seExclusive = s.Routes.exclusiveMatches()
    s.seTable = s.Routes.simpleTable()'''),
    ('cx = WrapConnection(conn, pooled.([]byte)[:0], s.logger)', '''buf := pooled.([]byte)[:0]
    var cutoff time.Time
    if _,tcp := conn.(*net.TCPConn); tcp && len(s.seTable) != 0 && !kernelPeekEnabled(conn) && !s.logger.Core().Enabled(zap.DebugLevel) {
        cutoff = time.Now().Add(time.Duration(s.MatchingTimeout))
        first := &Connection{Conn:conn, Logger:s.logger, buf:buf}
        used, err := s.trySimple(first, pooled, cutoff)
        if used {
            cx = first
            if err != nil {
                s.logger.Error("handling connection",zap.String("remote",conn.RemoteAddr().String()),zap.Error(err))
            }
            return
        }
        // The entire first read belongs to the ordinary matcher on fallback.
        buf = first.buf
    }
    cx = WrapConnection(conn, buf, s.logger)
    if !cutoff.IsZero() {
        cx.seCutoff = cutoff
        cx.bytesRead = uint64(len(buf))
    }''')])
edit('caddy-l4/layer4/connection.go',[
    ('seEligible, seDetached bool','seEligible, seDetached bool\n seCutoff time.Time')])
edit('caddy-l4/layer4/routes.go',[
    ('deadline := time.Now().Add(matchingTimeout)', '''deadline := time.Now().Add(matchingTimeout)
        if !cx.seCutoff.IsZero() {
            deadline = cx.seCutoff
            cx.seCutoff = time.Time{}
        }''')])
edit('caddy-l4/layer4/se_route.go',[],(here/'compact-route.go').read_text())
edit('caddy-l4/modules/l4tls/matcher.go',[
    ('"encoding/json"','"crypto/tls"\n "encoding/json"\n "strings"')],'''
// The fast-path contract applies only to a literal SNI-only rule.
// Use the original parser and Caddy's wildcard/IDNA matching semantics.
func (m *MatchTLS) SEStaticSNI() bool {
    if !m.SEExclusiveMatch() || m.logger.Core().Enabled(zap.DebugLevel) { return false }
    for _, name := range *m.matchers[0].(*caddytls.MatchServerName) {
        if strings.ContainsAny(name,"{}") {return false}
    }
    return true
}
func (m *MatchTLS) SEParseSNI(buf []byte) (string, bool) {
    raw := singleClientHello(buf)
    if raw == nil { return "",false }
    hello := readClientHello(raw,true)
    return hello.ServerName, true
}
func (m *MatchTLS) SEMatchesSNI(name string) bool {
    return m.matchers[0].(*caddytls.MatchServerName).Match(&tls.ClientHelloInfo{ServerName:name})
}
''')
edit('caddy-l4/modules/l4proxy/proxy.go',[],'''
// Opt in only for a terminal, static plain stream. In particular dialPeers
// cannot consult a replacer, choose a local address or run a TLS handshaker.
func (h *Handler) SEStaticTerminal() bool {
    if h.NeedsUnreadTCP() || len(h.Upstreams)!=1 || h.LoadBalancing == nil || h.logger.Core().Enabled(zap.DebugLevel) { return false }
    if _, ok := h.LoadBalancing.SelectionPolicy.(*RandomSelection); !ok {return false}
    u:=h.Upstreams[0]
    if u.TLS!=nil || len(u.peers)!=1 || len(u.localAddrs)!=0 || u.ResolverPreference!="" {return false}
    a:=u.peers[0].address
    return a!=nil && (a.Network=="unix" || a.Network=="tcp" || a.Network=="tcp4" || a.Network=="tcp6")
}
''')
edit('cmd/bedolaga-caddy/se_xhttp.go',[],'''
// NativeTLS uses the kernel peer and the original first read, never placeholders.
func (h *NativeTLS) SEStaticTerminal() bool { return true }
''')
subprocess.run(['gofmt','-w',*changes.values()],check=True)
for old,new in (('overlay','overlay'),('test','test')):
    o=json.loads((ref/(old+'.json')).read_text())
    o['Replace'].update(changes)
    if old=='test':
        o['Replace'][str(src/'caddy-l4/layer4/se_table_test.go')]=str(here/'compact-route_test.go')
    (out/(new+'.json')).write_text(json.dumps(o,indent=2))

