package certmagic

import (
 "crypto/tls"
 "crypto/x509"
 "io"
 "net"
 "testing"

 "go.uber.org/zap"
 "go.uber.org/zap/zapcore"
 "go.uber.org/zap/zaptest/observer"
)

type seAddrConn struct{ net.Conn }
func (*seAddrConn) LocalAddr() net.Addr { return &net.TCPAddr{IP:net.IPv4(127,0,0,1),Port:443} }
func (*seAddrConn) RemoteAddr() net.Addr { return &net.TCPAddr{IP:net.IPv4(127,0,0,3),Port:443} }
func seFixture(logger *zap.Logger)(*Config,*tls.ClientHelloInfo){
 c:=&Cache{cache:make(map[string]Certificate),cacheIndex:make(map[string][]string),logger:logger}
 name:="localhost"
 c.cacheCertificate(Certificate{Names:[]string{name},Certificate:tls.Certificate{Leaf:&x509.Certificate{DNSNames:[]string{name}}}})
 return &Config{Logger:logger,certCache:c},&tls.ClientHelloInfo{ServerName:name,Conn:&seAddrConn{}}
}
func TestSECacheDebug(t *testing.T) {
 core,logs:=observer.New(zap.DebugLevel)
 cfg,hello:=seFixture(zap.New(core))
 if _,err:=cfg.GetCertificate(hello);err!=nil{t.Fatal(err)}
 for _,msg:=range []string{"choosing certificate","default certificate selection results","matched certificate in cache"}{
  a:=logs.FilterMessage(msg).All()
  if len(a)!=1 || a[0].LoggerName!="handshake"{t.Fatal(msg,a)}
  if msg=="matched certificate in cache"{
   kv:=a[0].ContextMap()
   if kv["remote_ip"]!="127.0.0.3"||kv["remote_port"]!="443"||kv["subjects"]==nil{t.Fatal(kv)}
  }
 }
}
func BenchmarkSECache(b *testing.B){
 cfg,hello:=seFixture(zap.New(zapcore.NewCore(zapcore.NewJSONEncoder(zap.NewProductionEncoderConfig()),zapcore.AddSync(io.Discard),zap.InfoLevel)))
 b.ReportAllocs()
 for b.Loop(){
  cert,err:=cfg.GetCertificate(hello)
  if err!=nil||cert.Leaf.DNSNames[0]!="localhost"{b.Fatal(err)}
 }
}
