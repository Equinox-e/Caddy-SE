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
 "net/http"
 "context"
 "syscall"
 "os"
 "strconv"
 "strings"
 "sort"
 "sync"
 "sync/atomic"
 "time"
)
type mixGroup struct {Protocol string `json:"protocol"`; Socks string `json:"socks"`; Address string `json:"address"`; InnerTLS bool `json:"inner_tls"`; Connections int `json:"connections"`}
var mixConfig=flag.String("mix-config","","JSON array of exact mixed application connection groups")
var mixTargets []mixGroup
func loadMix(){
 if *mixConfig==""{return}
 data,err:=os.ReadFile(*mixConfig);if err!=nil{panic(err)}
 var groups []mixGroup;if err=json.Unmarshal(data,&groups);err!=nil{panic(err)}
 seen:=map[string]bool{};socksSeen:=map[string]bool{}
 for _,g:=range groups{
  if socksSeen[g.Socks]||g.Connections!=1||g.Socks==""||g.Address==""{panic("invalid mixed group")};seen[g.Protocol]=true;socksSeen[g.Socks]=true
  if g.Protocol!="reality"&&g.Protocol!="trojan"&&g.Protocol!="xhttp"{panic("unsupported mixed protocol")}
  if (g.Protocol=="reality")!=g.InnerTLS{panic("mixed inner TLS protocol mismatch")}
  for i:=0;i<g.Connections;i++{mixTargets=append(mixTargets,g)}
 }
 if len(mixTargets)!=*concurrency||len(seen)!=3{panic("mixed group counts must match total concurrency with three protocols")}
 if *churn{panic("mixed churn is not supported")}
}
var controlURL=flag.String("control-url","","authenticated measurement endpoint on the lab server")
var controlToken=flag.String("control-token","","ephemeral lab measurement token")
// Reuse the authenticated control TCP connection between snapshots.
// The request timeout and payload/readiness checks remain unchanged.
var controlInterface=flag.String("control-interface","","Optional Linux interface for the laboratory control TCP socket")
func controlDial(ctx context.Context,network,address string)(net.Conn,error){
 dialer:=net.Dialer{Timeout:10*time.Second}
 if *controlInterface!="" {
  if _,err:=net.InterfaceByName(*controlInterface);err!=nil{return nil,err}
  dialer.Control=func(network,address string,raw syscall.RawConn)error{
   var optionErr error
   err:=raw.Control(func(fd uintptr){optionErr=syscall.SetsockoptString(int(fd),syscall.SOL_SOCKET,syscall.SO_BINDTODEVICE,*controlInterface)})
   if err!=nil{return err};return optionErr
  }
 }
 return dialer.DialContext(ctx,network,address)
}
var controlClient=&http.Client{Timeout:10*time.Second,Transport:&http.Transport{Proxy:nil,DialContext:controlDial,MaxIdleConns:1,MaxIdleConnsPerHost:1,IdleConnTimeout:120*time.Second}}
func notifyWindow(action string) map[string]any {
 if *controlURL=="" { panic("external benchmark requires a control endpoint") }
 request,err:=http.NewRequest("POST",*controlURL+"/"+action,nil);if err!=nil{panic(err)}
 request.Header.Set("Authorization","Bearer "+*controlToken)
 response,err:=controlClient.Do(request);if err!=nil{panic(err)};defer response.Body.Close()
 if response.StatusCode!=200{panic(fmt.Sprintf("control %s returned %d",action,response.StatusCode))}
 result:=map[string]any{};if err=json.NewDecoder(response.Body).Decode(&result);err!=nil{panic(err)};if _,err=io.Copy(io.Discard,response.Body);err!=nil{panic(err)};return result
}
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
var pipelineDepth=flag.Int("pipeline-depth",16,"bounded outstanding frames per application flow; zero uses serial echo")
var initialLatency=flag.Bool("initial-latency-breakdown",false,"diagnostic only: separate first four roundtrips per connection from later traffic")
var latencyResolution=flag.Int("latency-resolution-us",0,"laboratory histogram resolution below 5ms; zero preserves historical bins")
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
func connect() (net.Conn,error){return connectWith(*socks,*address,*innerTLS)}
func connectWith(socksAddress,targetAddress string,inner bool) (net.Conn,error){
 d:=&net.Dialer{Timeout:5*time.Second}
 if socksAddress==""{return tls.DialWithDialer(d,"tcp",targetAddress,&tls.Config{ServerName:*sni,InsecureSkipVerify:true,MinVersion:tls.VersionTLS13})}
 c,e:=d.Dial("tcp",socksAddress);if e!=nil{return nil,e};c.SetDeadline(time.Now().Add(5*time.Second))
 fail:=func(err error)(net.Conn,error){c.Close();return nil,err}
 if _,e=c.Write([]byte{5,1,0});e!=nil{return fail(e)};b:=make([]byte,2);if _,e=io.ReadFull(c,b);e!=nil{return fail(e)};if b[1]!=0{return fail(fmt.Errorf("SOCKS auth %v",b))}
 host,port,_:=net.SplitHostPort(targetAddress);ip:=net.ParseIP(host).To4();p,_:=strconv.Atoi(port);req:=append([]byte{5,1,0,1},ip...);req=append(req,byte(p>>8),byte(p));if _,e=c.Write(req);e!=nil{return fail(e)}
 b=make([]byte,4);if _,e=io.ReadFull(c,b);e!=nil{return fail(e)};if b[1]!=0{return fail(fmt.Errorf("SOCKS reply %v",b))};n:=6;if b[3]==4{n=18};if b[3]==3{b=make([]byte,1);io.ReadFull(c,b);n=int(b[0])+2};if _,e=io.CopyN(io.Discard,c,int64(n));e!=nil{return fail(e)}
 c.SetDeadline(time.Time{})
 if inner{c.SetDeadline(time.Now().Add(10*time.Second));t:=tls.Client(c,&tls.Config{ServerName:*sni,InsecureSkipVerify:true,MinVersion:tls.VersionTLS13});if e=t.Handshake();e!=nil{return fail(e)};c.SetDeadline(time.Time{});return t,nil}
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
func main(){flag.Parse();loadMix();if *mode=="backend"||*mode=="echo"||*mode=="tls-echo"{backend();return};if *churn{runChurn();return}
 if *rateKiB<0 || (*rateKiB>0 && *idle){panic("invalid paced workload")}
 if *warmupRounds<0 || *settle<0 || (*warmupRounds>0 && *idle){panic("invalid application warmup")}
 var bytesDone,failures,opened atomic.Int64
 protocolOpened:=make([]atomic.Int64,*concurrency);protocolBytes:=make([]atomic.Int64,*concurrency)

 bounds:=latencyBounds(*latencyResolution)
 latencyBins:=make([]atomic.Int64,len(bounds));var lateStarts atomic.Int64
 var ordinalLatency [2][]atomic.Int64
 for part:=range ordinalLatency{ordinalLatency[part]=make([]atomic.Int64,len(bounds))}
 perConnection:=make([]atomic.Int64,*concurrency)
 var period time.Duration;var windowStart time.Time
 if *rateKiB>0{period=time.Duration(float64(2**size)/(*rateKiB*1024)*float64(time.Second));if period<=0{panic("rate exceeds timer resolution")}}
 var wg sync.WaitGroup
 ready:=make(chan struct{});stop:=make(chan struct{})
 var mu sync.Mutex;var conns []net.Conn;var latencies []float64
 for i:=0;i<*concurrency;i++{wg.Add(1);go func(index int){defer wg.Done();start:=time.Now()
  var c net.Conn;var e error
  if len(mixTargets)>0{g:=mixTargets[index];c,e=connectWith(g.Socks,g.Address,g.InnerTLS)}else{c,e=connect()}
  if e!=nil{fmt.Fprintf(os.Stderr,"external connect error: %v\n",e);failures.Add(1);return};defer c.Close();mu.Lock();conns=append(conns,c);latencies=append(latencies,float64(time.Since(start).Microseconds())/1000);mu.Unlock()
  var payload,reply []byte
  if *warmupRounds>0{payload=make([]byte,*size);rand.Read(payload);reply=make([]byte,*size)
   for round:=0;round<*warmupRounds;round++{c.SetDeadline(time.Now().Add(10*time.Second));_,e=c.Write(payload);if e==nil{_,e=io.ReadFull(c,reply)};if e!=nil||!bytes.Equal(payload,reply){fmt.Fprintf(os.Stderr,"external warmup error: connection=%d round=%d error=%v equal=%v\n",index,round,e,bytes.Equal(payload,reply));failures.Add(1);return}}
   if e=c.SetDeadline(time.Time{});e!=nil{failures.Add(1);return}
  }
  opened.Add(1);protocolOpened[index].Add(1)
  <-ready;if *idle{<-stop;c.SetDeadline(time.Now().Add(5*time.Second));probe:=[]byte("idle-alive");ack:=make([]byte,len(probe));_,e=c.Write(probe);if e==nil{_,e=io.ReadFull(c,ack)};if e!=nil||!bytes.Equal(probe,ack){failures.Add(1)};return}
  if payload==nil{payload=make([]byte,*size);rand.Read(payload);reply=make([]byte,*size)}
  if *pipelineDepth>0 {
   if period<=0 || *size<8 || *pipelineDepth>64 {panic("invalid pipelined workload")}
   type sentFrame struct {sequence uint64; started time.Time}
   sent:=make(chan sentFrame,*pipelineDepth);slots:=make(chan struct{},*pipelineDepth)
   for j:=0;j<*pipelineDepth;j++{slots<-struct{}{}}
   writerDone:=make(chan struct{})
   go func(){
    defer close(writerDone);defer close(sent)
    frame:=append([]byte(nil),payload...)
    next:=windowStart.Add(time.Duration(index)*period/time.Duration(*concurrency))
    for sequence:=uint64(1);;sequence++ {
     if wait:=time.Until(next);wait>0{timer:=time.NewTimer(wait);select{case <-stop:timer.Stop();return;case <-timer.C:}}
     select{case <-stop:return;case <-slots:}
     started:=time.Now();if started.Sub(next)>period{lateStarts.Add(1)};next=next.Add(period)
     binary.BigEndian.PutUint64(frame[:8],sequence)
     select{case <-stop:return;case sent<-sentFrame{sequence,started}:}
     c.SetWriteDeadline(time.Now().Add(10*time.Second))
     if written,e:=c.Write(frame);e!=nil||written!=len(frame){select{case <-stop:default:fmt.Fprintf(os.Stderr,"pipeline write error: connection=%d sequence=%d bytes=%d error=%v\n",index,sequence,written,e)};c.Close();return}
    }
   }()
   defer func(){c.Close();<-writerDone}()
   for {
    var frame sentFrame
    select{case <-stop:return;case value,ok:=<-sent:if !ok{select{case <-stop:default:failures.Add(1)};return};frame=value}
    c.SetReadDeadline(time.Now().Add(10*time.Second))
    if _,e:=io.ReadFull(c,reply);e!=nil{select{case <-stop:default:fmt.Fprintf(os.Stderr,"pipeline read error: connection=%d sequence=%d error=%v\n",index,frame.sequence,e);failures.Add(1)};return}
    if binary.BigEndian.Uint64(reply[:8])!=frame.sequence || !bytes.Equal(reply[8:],payload[8:]){fmt.Fprintf(os.Stderr,"pipeline verification error: connection=%d expected_sequence=%d observed_sequence=%d payload_equal=%v\n",index,frame.sequence,binary.BigEndian.Uint64(reply[:8]),bytes.Equal(reply[8:],payload[8:]));failures.Add(1);return}
    bytesDone.Add(int64(2*len(payload)));protocolBytes[index].Add(int64(2*len(payload)))
    perConnection[index].Add(1)
    ms:=float64(time.Since(frame.started).Microseconds())/1000
    latencyBins[sort.SearchFloat64s(bounds,ms)].Add(1)
    select{case <-stop:return;case slots<-struct{}{}:}
   }
  }
  next:=windowStart.Add(time.Duration(index)*period/time.Duration(*concurrency))
  for{select{case <-stop:return;default:}
   var operationStart time.Time
   if period>0 {
    if wait:=time.Until(next);wait>0{timer:=time.NewTimer(wait);select{case <-stop:timer.Stop();return;case <-timer.C:}}
    operationStart=time.Now();if operationStart.Sub(next)>period{lateStarts.Add(1)};next=next.Add(period)
   }
   c.SetDeadline(time.Now().Add(10*time.Second));if _,e=c.Write(payload);e!=nil{select{case <-stop:default:failures.Add(1)};return}
   if _,e=io.ReadFull(c,reply);e!=nil{select{case <-stop:default:failures.Add(1)};return}
   if !bytes.Equal(payload,reply){failures.Add(1);return};bytesDone.Add(int64(2*len(payload)));protocolBytes[index].Add(int64(2*len(payload)))
   if period>0{sequence:=perConnection[index].Add(1);ms:=float64(time.Since(operationStart).Microseconds())/1000;j:=sort.SearchFloat64s(bounds,ms);latencyBins[j].Add(1);if *initialLatency{part:=1;if sequence<=4{part=0};ordinalLatency[part][j].Add(1)}}
  }
 }(i);if *ramp>0{time.Sleep(time.Second/time.Duration(*ramp))}}
 readinessBudget:=20*time.Second+time.Duration(*warmupRounds)*10*time.Second;if *innerTLS||len(mixTargets)>0{readinessBudget+=10*time.Second};deadline:=time.Now().Add(readinessBudget);for opened.Load()+failures.Load()<int64(*concurrency)&&time.Now().Before(deadline){time.Sleep(10*time.Millisecond)}
 openedBeforeWindow:=opened.Load()
 if *settle>0{time.Sleep(*settle)}
 if openedBeforeWindow!=int64(*concurrency)||failures.Load()!=0{panic(fmt.Sprintf("external readiness failed: opened=%d failures=%d",openedBeforeWindow,failures.Load()))};beginProof:=notifyWindow("begin");if beginProof["original_ip_present"]!=true{panic("external source IP not verified")};h0:=hostBusyCPU();g0:=cpuPid(os.Getpid());e0:=extraCPU();c0:=cpu();start:=time.Now();windowStart=start;close(ready);time.Sleep(*duration);elapsed:=time.Since(start).Seconds();bWindow:=bytesDone.Load();mixedBytes:=map[string]int64{};mixedOpened:=map[string]int64{}
 if len(mixTargets)>0{bWindow=0;for i,g:=range mixTargets{value:=protocolBytes[i].Load();mixedBytes[g.Protocol]+=value;bWindow+=value;mixedOpened[g.Protocol]+=protocolOpened[i].Load()}}
 c1:=cpu();e1:=extraCPU();for k,v:=range e1{e1[k]=v-e0[k]};h1:=hostBusyCPU();g1:=cpuPid(os.Getpid());memory:=rss()
 bins:=make([]int64,len(bounds));var ops int64;for j:=range bins{bins[j]=latencyBins[j].Load();ops+=bins[j]};lateWindow:=lateStarts.Load()
 ordinalBins:=make([][]int64,2);if *initialLatency{for part:=range ordinalBins{ordinalBins[part]=make([]int64,len(bounds));for j:=range bounds{ordinalBins[part][j]=ordinalLatency[part][j].Load()}}}
 counts:=make([]int64,*concurrency);for j:=range counts{counts[j]=perConnection[j].Load()};close(stop)
 if !*idle{mu.Lock();for _,c:=range conns{c.Close()};mu.Unlock()};wg.Wait()
 serverWindow:=notifyWindow("end")
 b:=bWindow;result:=map[string]any{"connections":*concurrency,"opened":opened.Load(),"errors":failures.Load(),"seconds":elapsed,"bytes":b,"gbps":float64(b)*8/elapsed/1e9,"caddy_cpu_seconds":c1-c0,"caddy_cpu_pct":(c1-c0)/elapsed*100,"rss_bytes":memory,"size":*size,"idle":*idle,"handshake_ms":latencies}
 if len(mixTargets)>0{result["mixed_workload"]=true;result["mixed_protocol_bytes"]=mixedBytes;result["mixed_protocol_opened"]=mixedOpened;result["mixed_generator_base"]="r4";result["independent_outbound_clients"]=true;result["logical_client_count"]=len(mixTargets)}
 result["external_control_interface"]=*controlInterface
 result["external_server_window"]=serverWindow
 result["windows_proc_cpu_fields_available"]=false
 result["extra_process_cpu_seconds"]=e1
 result["host_busy_cpu_seconds"]=h1-h0
 result["generator_cpu_seconds"]=g1-g0
 result["opened_before_window"]=openedBeforeWindow
 result["latency_histogram_version"]="local-fine-r4"
 if *latencyResolution>0{result["latency_histogram_version"]="local-fine-r5";result["latency_resolution_us"]=*latencyResolution}
 result["workload_mode"]="bounded-pipelined-sequenced-echo";result["pipeline_depth"]=*pipelineDepth
 result["readiness_budget_seconds"]=readinessBudget.Seconds();result["warmup_roundtrips"]=*warmupRounds;result["settle_seconds"]=settle.Seconds()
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

func latencyBounds(resolution int) []float64 {
	coarse := []float64{0.05,0.1,0.2,0.3,0.5,0.75,1,1.25,1.5,1.75,2,2.5,3,3.5,4,4.5,5,6,7,8,10,15,20,30,50,75,100,125,150,175,200,225,250,275,300,350,400,450,500,600,700,800,900,1000,1500,2000,5000,10000,30000,1e+30}
	if resolution == 0 { return coarse }
	if resolution < 1 || resolution > 1000 { panic("invalid latency resolution: require 1..1000us or zero") }
	bounds := make([]float64, 0, 5000/resolution+len(coarse))
	for us := resolution; us < 5000; us += resolution { bounds = append(bounds, float64(us)/1000) }
	bounds = append(bounds, 5)
	for _, upper := range coarse { if upper > 5 { bounds = append(bounds, upper) } }
	return bounds
}
