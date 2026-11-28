// TLS opaque-traffic benchmark. This is a Caddy transport microbenchmark,
// not a substitute for the separate Xray VPN end-to-end benchmark.
package main
import (
 "bytes"
 "crypto/ecdsa"
 "crypto/elliptic"
 "crypto/rand"
 "crypto/tls"
 "crypto/x509"
 "crypto/x509/pkix"
 "encoding/binary"
 "encoding/json"
 "encoding/pem"
 "flag"
 "fmt"
 "io"
 "math/big"
 "net"
 "os"
 "strconv"
 "strings"
 "sync"
 "sync/atomic"
 "time"
)
var mode=flag.String("mode","client","")
var address=flag.String("addr","127.0.0.1:18443","")
var sni=flag.String("sni","vision.bench.local","")
var concurrency=flag.Int("connections",16,"")
var duration=flag.Duration("duration",20*time.Second,"")
var size=flag.Int("size",65536,"")
var pid=flag.Int("pid",0,"")
var idle=flag.Bool("idle",false,"")
var socks=flag.String("socks","","")
var innerTLS=flag.Bool("inner-tls",false,"")
var churn=flag.Bool("churn",false,"")
var ramp=flag.Int("ramp",0,"connection starts per second; zero means a burst")
var extraPids=flag.String("extra-pids","","comma-separated process PIDs sampled during the same measurement window")
var rateKiB=flag.Float64("rate-kib",0,"paced application KiB/s per connection, counting both directions; zero is saturation")
var initialLatency=flag.Bool("initial-latency-breakdown",false,"diagnostic only: separate first four roundtrips per connection from later traffic")
var warmupRounds=flag.Int("warmup-roundtrips",0,"application payload roundtrips verified before the measurement window")
var settle=flag.Duration("settle",0,"idle interval after all application warmups, before sampling CPU")
func cpuPid(process int)float64{
 b,e:=os.ReadFile(fmt.Sprintf("/proc/%d/stat",process));if e!=nil{return 0}
 f:=strings.Fields(string(b)[strings.LastIndex(string(b),")")+2:]);u,_:=strconv.ParseFloat(f[11],64);s,_:=strconv.ParseFloat(f[12],64);return (u+s)/100
}
func cpu()float64{return cpuPid(*pid)}
func hostBusyCPU()float64{
 b,e:=os.ReadFile("/proc/stat");if e!=nil{return 0};f:=strings.Fields(strings.SplitN(string(b),"\n",2)[0]);var total float64
 for _,i:=range []int{1,2,3,6,7}{if i<len(f){v,_:=strconv.ParseFloat(f[i],64);total+=v}}
 return total/100
}
func extraCPU()map[string]float64{m:=map[string]float64{};for _,s:=range strings.Split(*extraPids,","){if p,e:=strconv.Atoi(s);e==nil{m[s]=cpuPid(p)}};return m}
func rss()int64{b,_:=os.ReadFile(fmt.Sprintf("/proc/%d/status",*pid));for _,l:=range strings.Split(string(b),"\n"){if strings.HasPrefix(l,"VmRSS:"){f:=strings.Fields(l);n,_:=strconv.ParseInt(f[1],10,64);return n*1024}};return 0}
func cert()tls.Certificate{
 k,_:=ecdsa.GenerateKey(elliptic.P256(),rand.Reader);tmpl:=&x509.Certificate{SerialNumber:big.NewInt(1),Subject:pkix.Name{CommonName:"bench.local"},DNSNames:[]string{"*.bench.local"},NotBefore:time.Now().Add(-time.Hour),NotAfter:time.Now().Add(48*time.Hour),KeyUsage:x509.KeyUsageDigitalSignature,ExtKeyUsage:[]x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth}}
 der,_:=x509.CreateCertificate(rand.Reader,tmpl,tmpl,&k.PublicKey,k);kb,_:=x509.MarshalECPrivateKey(k)
 c,_:=tls.X509KeyPair(pem.EncodeToMemory(&pem.Block{Type:"CERTIFICATE",Bytes:der}),pem.EncodeToMemory(&pem.Block{Type:"EC PRIVATE KEY",Bytes:kb}));return c
}
func backend(){
 cfg:=&tls.Config{Certificates:[]tls.Certificate{cert()},MinVersion:tls.VersionTLS13,NextProtos:[]string{"h2","http/1.1"}}
 l,e:=net.Listen("tcp",*address);if e!=nil{panic(e)}
 for{c,e:=l.Accept();if e!=nil{panic(e)};go func(){defer c.Close();c.SetDeadline(time.Now().Add(10*time.Minute))
  if *mode=="echo"{io.Copy(c,c);return}
  if *mode=="tls-echo"{t:=tls.Server(c,cfg);if e:=t.Handshake();e!=nil{return};io.Copy(t,t);return}
  h:=make([]byte,16);if _,e:=io.ReadFull(c,h);e!=nil{return}
  if !bytes.Equal(h[:12],[]byte("\r\n\r\n\x00\r\nQUIT\n"))||h[12]!=0x21||h[13]!=0x11{fmt.Fprintln(os.Stderr,"invalid PROXY v2");return}
  n:=int(binary.BigEndian.Uint16(h[14:]));if n!=12{fmt.Fprintln(os.Stderr,"invalid address length");return};p:=make([]byte,n);if _,e:=io.ReadFull(c,p);e!=nil{return}
  remote:=c.RemoteAddr().(*net.TCPAddr);if !net.IP(p[:4]).Equal(remote.IP)||int(binary.BigEndian.Uint16(p[8:10]))==0{fmt.Fprintln(os.Stderr,"invalid original source");return}
  t:=tls.Server(c,cfg);if e:=t.Handshake();e!=nil{return};io.Copy(t,t)
 }()}
}
func connect() (net.Conn,error){
 d:=&net.Dialer{Timeout:5*time.Second}
 if *socks==""{return tls.DialWithDialer(d,"tcp",*address,&tls.Config{ServerName:*sni,InsecureSkipVerify:true,MinVersion:tls.VersionTLS13})}
 c,e:=d.Dial("tcp",*socks);if e!=nil{return nil,e};c.SetDeadline(time.Now().Add(5*time.Second))
 fail:=func(err error)(net.Conn,error){c.Close();return nil,err}
 if _,e=c.Write([]byte{5,1,0});e!=nil{return fail(e)};b:=make([]byte,2);if _,e=io.ReadFull(c,b);e!=nil{return fail(e)};if b[1]!=0{return fail(fmt.Errorf("SOCKS auth %v",b))}
 host,port,_:=net.SplitHostPort(*address);ip:=net.ParseIP(host).To4();p,_:=strconv.Atoi(port);req:=append([]byte{5,1,0,1},ip...);req=append(req,byte(p>>8),byte(p));if _,e=c.Write(req);e!=nil{return fail(e)}
 b=make([]byte,4);if _,e=io.ReadFull(c,b);e!=nil{return fail(e)};if b[1]!=0{return fail(fmt.Errorf("SOCKS reply %v",b))};n:=6;if b[3]==4{n=18};if b[3]==3{b=make([]byte,1);io.ReadFull(c,b);n=int(b[0])+2};if _,e=io.CopyN(io.Discard,c,int64(n));e!=nil{return fail(e)}
 c.SetDeadline(time.Time{})
 if *innerTLS{t:=tls.Client(c,&tls.Config{ServerName:*sni,InsecureSkipVerify:true,MinVersion:tls.VersionTLS13});if e=t.Handshake();e!=nil{return fail(e)};return t,nil}
 // SOCKS success can precede the VPN handshake. Confirm end-to-end readiness
 // with a small first payload before measuring bulk transfer or latency.
 c.SetDeadline(time.Now().Add(5*time.Second));probe:=[]byte("bedolaga-ready");if _,e=c.Write(probe);e!=nil{return fail(e)};ack:=make([]byte,len(probe));if _,e=io.ReadFull(c,ack);e!=nil{return fail(e)};if !bytes.Equal(probe,ack){return fail(fmt.Errorf("readiness payload mismatch"))};c.SetDeadline(time.Time{});return c,nil
}
func runChurn(){
 var completed,failures atomic.Int64;var wg sync.WaitGroup
 deadline:=time.Now().Add(*duration);start:=time.Now();c0:=cpu()
 for i:=0;i<*concurrency;i++{wg.Add(1);go func(){defer wg.Done();payload:=make([]byte,*size);rand.Read(payload);reply:=make([]byte,*size)
  for time.Now().Before(deadline){c,e:=connect();if e!=nil{if time.Now().Before(deadline){failures.Add(1)};continue};c.SetDeadline(deadline)
   _,e=c.Write(payload);if e==nil{_,e=io.ReadFull(c,reply)};c.Close()
   if e==nil&&bytes.Equal(payload,reply){completed.Add(1)}else if time.Now().Before(deadline){failures.Add(1)}
  }
 }()};wg.Wait();elapsed:=time.Since(start).Seconds();used:=cpu()-c0
 r:=map[string]any{"churn":true,"connections":*concurrency,"completed":completed.Load(),"errors":failures.Load(),"seconds":elapsed,"connections_per_second":float64(completed.Load())/elapsed,"caddy_cpu_seconds":used,"rss_bytes":rss(),"bytes":completed.Load()*int64(2**size)}
 if used>0{r["connections_per_cpu_second"]=float64(completed.Load())/used};json.NewEncoder(os.Stdout).Encode(r)
}
func main(){flag.Parse();if *mode=="backend"||*mode=="echo"||*mode=="tls-echo"{backend();return};if *churn{runChurn();return}
 if *rateKiB<0 || (*rateKiB>0 && *idle){panic("invalid paced workload")}
 if *warmupRounds<0 || *settle<0 || (*warmupRounds>0 && *idle){panic("invalid application warmup")}
 var bytesDone,failures,opened atomic.Int64
 var latencyBins [15]atomic.Int64;var lateStarts atomic.Int64
 var ordinalLatency [2][15]atomic.Int64
 perConnection:=make([]atomic.Int64,*concurrency)
 bounds:=[]float64{1,2,5,10,20,50,100,200,500,1000,2000,5000,10000,30000,1e30}
 var period time.Duration;var windowStart time.Time
 if *rateKiB>0{period=time.Duration(float64(2**size)/(*rateKiB*1024)*float64(time.Second));if period<=0{panic("rate exceeds timer resolution")}}
 var wg sync.WaitGroup
 ready:=make(chan struct{});stop:=make(chan struct{})
 var mu sync.Mutex;var conns []net.Conn;var latencies []float64
 for i:=0;i<*concurrency;i++{wg.Add(1);go func(index int){defer wg.Done();start:=time.Now()
  c,e:=connect()
  if e!=nil{failures.Add(1);return};defer c.Close();mu.Lock();conns=append(conns,c);latencies=append(latencies,float64(time.Since(start).Microseconds())/1000);mu.Unlock()
  var payload,reply []byte
  if *warmupRounds>0{payload=make([]byte,*size);rand.Read(payload);reply=make([]byte,*size)
   for round:=0;round<*warmupRounds;round++{c.SetDeadline(time.Now().Add(10*time.Second));_,e=c.Write(payload);if e==nil{_,e=io.ReadFull(c,reply)};if e!=nil||!bytes.Equal(payload,reply){failures.Add(1);return}}
   if e=c.SetDeadline(time.Time{});e!=nil{failures.Add(1);return}
  }
  opened.Add(1)
  <-ready;if *idle{<-stop;c.SetDeadline(time.Now().Add(5*time.Second));probe:=[]byte("idle-alive");ack:=make([]byte,len(probe));_,e=c.Write(probe);if e==nil{_,e=io.ReadFull(c,ack)};if e!=nil||!bytes.Equal(probe,ack){failures.Add(1)};return}
  if payload==nil{payload=make([]byte,*size);rand.Read(payload);reply=make([]byte,*size)}
  next:=windowStart.Add(time.Duration(index)*period/time.Duration(*concurrency))
  for{select{case <-stop:return;default:}
   var operationStart time.Time
   if period>0 {
    if wait:=time.Until(next);wait>0{timer:=time.NewTimer(wait);select{case <-stop:timer.Stop();return;case <-timer.C:}}
    operationStart=time.Now();if operationStart.Sub(next)>period{lateStarts.Add(1)};next=next.Add(period)
   }
   c.SetDeadline(time.Now().Add(10*time.Second));if _,e=c.Write(payload);e!=nil{select{case <-stop:default:failures.Add(1)};return}
   if _,e=io.ReadFull(c,reply);e!=nil{select{case <-stop:default:failures.Add(1)};return}
   if !bytes.Equal(payload,reply){failures.Add(1);return};bytesDone.Add(int64(2*len(payload)))
   if period>0{sequence:=perConnection[index].Add(1);ms:=float64(time.Since(operationStart).Microseconds())/1000;for j,b:=range bounds{if ms<=b{latencyBins[j].Add(1);if *initialLatency{part:=1;if sequence<=4{part=0};ordinalLatency[part][j].Add(1)};break}}}
  }
 }(i);if *ramp>0{time.Sleep(time.Second/time.Duration(*ramp))}}
 deadline:=time.Now().Add(20*time.Second);for opened.Load()+failures.Load()<int64(*concurrency)&&time.Now().Before(deadline){time.Sleep(10*time.Millisecond)}
 openedBeforeWindow:=opened.Load()
 if *settle>0{time.Sleep(*settle)}
 h0:=hostBusyCPU();g0:=cpuPid(os.Getpid());e0:=extraCPU();c0:=cpu();start:=time.Now();windowStart=start;close(ready);time.Sleep(*duration);elapsed:=time.Since(start).Seconds();bWindow:=bytesDone.Load();c1:=cpu();e1:=extraCPU();for k,v:=range e1{e1[k]=v-e0[k]};h1:=hostBusyCPU();g1:=cpuPid(os.Getpid());memory:=rss()
 bins:=make([]int64,len(bounds));var ops int64;for j:=range bins{bins[j]=latencyBins[j].Load();ops+=bins[j]};lateWindow:=lateStarts.Load()
 ordinalBins:=make([][]int64,2);if *initialLatency{for part:=range ordinalBins{ordinalBins[part]=make([]int64,len(bounds));for j:=range bounds{ordinalBins[part][j]=ordinalLatency[part][j].Load()}}}
 counts:=make([]int64,*concurrency);for j:=range counts{counts[j]=perConnection[j].Load()};close(stop)
 if !*idle{mu.Lock();for _,c:=range conns{c.Close()};mu.Unlock()};wg.Wait()
 b:=bWindow;result:=map[string]any{"connections":*concurrency,"opened":opened.Load(),"errors":failures.Load(),"seconds":elapsed,"bytes":b,"gbps":float64(b)*8/elapsed/1e9,"caddy_cpu_seconds":c1-c0,"caddy_cpu_pct":(c1-c0)/elapsed*100,"rss_bytes":memory,"size":*size,"idle":*idle,"handshake_ms":latencies}
 result["extra_process_cpu_seconds"]=e1
 result["host_busy_cpu_seconds"]=h1-h0
 result["generator_cpu_seconds"]=g1-g0
 result["opened_before_window"]=openedBeforeWindow
 result["warmup_roundtrips"]=*warmupRounds;result["settle_seconds"]=settle.Seconds()
 if period>0{
  offered:=*rateKiB*1024*float64(*concurrency)*elapsed
  result["rate_kib_per_connection"]=*rateKiB;result["offered_bytes"]=offered;result["delivery_fraction"]=float64(b)/offered
  result["roundtrip_ms_bin_upper_bounds"]=bounds;result["roundtrip_histogram"]=bins;result["completed_roundtrips"]=ops;result["late_starts"]=lateWindow
  if *initialLatency{result["first_four_roundtrips_histogram"]=ordinalBins[0];result["later_roundtrips_histogram"]=ordinalBins[1];result["initial_latency_diagnostic"]=true}
  result["connection_completed_roundtrips"]=counts
  minimum:=int64(1<<62);for _,n:=range counts{if n<minimum{minimum=n}}
  result["minimum_connection_delivery_fraction"]=float64(minimum)*float64(2**size)/(*rateKiB*1024*elapsed)
  for _,pct:=range []int{50,95,99}{var seen int64;for j,n:=range bins{seen+=n;if seen*100>=ops*int64(pct)&&ops>0{result[fmt.Sprintf("roundtrip_p%d_ms_upper_bound",pct)]=bounds[j];break}}}
 }
 if b>0{result["cpu_seconds_per_gib"]=(c1-c0)/(float64(b)/(1<<30))}
 json.NewEncoder(os.Stdout).Encode(result)
}
