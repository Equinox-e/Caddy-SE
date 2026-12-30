package main
import (
 "crypto/tls"
 "crypto/x509"
 "net"
 "time"
 "fmt"
 "os"
)
func main(){
 roots:=x509.NewCertPool()
 pem,e:=os.ReadFile(os.Args[1])
 if e!=nil||!roots.AppendCertsFromPEM(pem){panic("fixture certificate missing")}
 for _,proto:=range []string{"h2","http/1.1"} {
  socket,e:=net.DialTimeout("unix","/tmp/site/test.sock",3*time.Second)
  if e!=nil{panic(e)}
  if e=socket.SetDeadline(time.Now().Add(4*time.Second));e!=nil{panic(e)}
  c:=tls.Client(socket,&tls.Config{ServerName:"vision.test",RootCAs:roots,NextProtos:[]string{proto},MinVersion:tls.VersionTLS13})
  if e=c.Handshake();e!=nil{panic(e)}
  s:=c.ConnectionState()
  if len(s.VerifiedChains)==0||s.NegotiatedProtocol!=proto||s.DidResume{panic("unexpected negotiation")}
  fmt.Println(s.NegotiatedProtocol,tls.VersionName(s.Version),tls.CipherSuiteName(s.CipherSuite),s.CurveID.String())
  c.Close()
 }
}
