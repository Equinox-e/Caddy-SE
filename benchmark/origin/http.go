package main

import (
 "bufio"
 "bytes"
 "context"
 "crypto/tls"
 "crypto/x509"
 "encoding/json"
 "flag"
 "fmt"
 "io"
 "log"
 "net"
 "net/http"
 "os"
 "sort"
 "strconv"
 "strings"
 "sync"
 "sync/atomic"
 "time"
)

// Load generator for fixed-size verified HTTP responses.
type requestDeadlineTimer interface {
	wait(time.Time) error
	close() error
}

var openRequestDeadlineTimer func() (requestDeadlineTimer, error)

func main() {
 mode:=flag.String("mode","load","origin or load")
 addr:=flag.String("addr","127.0.0.1:18081","origin listen address")
 url:=flag.String("url","http://127.0.0.1:18080/","proxy URL")
 total:=flag.Int("requests",500000,"measured requests")
 concurrency:=flag.Int("concurrency",50,"concurrent HTTP workers")
 warmup:=flag.Int("warmup",1000,"sequential warmup requests (excluded from measured RPS)")
 rate:=flag.Int("rate",0,"scheduled requests per second; zero preserves closed-loop mode")
 kernelPacing:=flag.Bool("kernel-pacing",false,"use Linux timerfd deadlines for paced request dispatch (requires the Linux timer source)")
 windowControl:=flag.String("window-control","","trusted measurement coordinator URL; uses HTTP_WINDOW_TOKEN")
 fixed:=flag.Bool("fixed-connections",false,"one TCP connection per worker for timed HTTP/1.1 requests")
 fixedCA := flag.String("fixed-ca-file", "", "PEM trust bundle for fixed HTTPS connections (replaces system roots)")
 h2Connections:=flag.Int("h2-connections",0,"number of persistent TLS 1.3 HTTP/2 connections (HTTPS load mode)")
 caFile:=flag.String("h2-ca-file","","PEM trust bundle for HTTP/2 (replaces system roots)")
 responseBytes := flag.Int("response-bytes", 1024, "number of bytes served or verified per response")
 reuseBody := flag.Bool("reuse-body-buffer", false, "reuse fixed buffers when verifying response bodies")
 timingsFile:=flag.String("timings-json","","optional raw per-request nanosecond timing file")
 flag.Parse()
 if *responseBytes <= 0 {
  panic("-response-bytes must be positive")
 }
 if *fixedCA != "" && !*fixed {
  panic("-fixed-ca-file requires -fixed-connections")
 }
 token:=os.Getenv("HTTP_WINDOW_TOKEN")
 if *windowControl!="" && token=="" {panic("measurement token missing")}
 controlClient:=&http.Client{Transport:&http.Transport{Proxy:nil},Timeout:10*time.Second}
 control:=func(phase string) map[string]any {
  req,err:=http.NewRequest("POST",strings.TrimRight(*windowControl,"/")+"/"+phase,nil);if err!=nil{panic("invalid measurement URL")}
  req.Header.Set("Authorization","Bearer "+token)
  response,err:=controlClient.Do(req);if err!=nil{panic("measurement coordinator unavailable")}
  defer response.Body.Close()
  if response.StatusCode!=http.StatusOK {panic("measurement coordinator rejected phase")}
  var payload map[string]any
  decoder:=json.NewDecoder(io.LimitReader(response.Body,1<<20));decoder.UseNumber()
  if decoder.Decode(&payload)!=nil || payload["ok"]!=true || payload["phase"]!=phase {panic("invalid measurement response")}
  return payload
 }
 if *total<1 || *concurrency<1 || *warmup<0 || *rate<0 || *rate>10000000 {panic("invalid requests/concurrency/warmup/rate")}
 if *kernelPacing && (*rate<=0 || *mode!="load" || openRequestDeadlineTimer==nil) {panic("kernel pacing requires a positive rate and the Linux timer build")}
	if *h2Connections != 0 || *caFile != "" {
		req, err := http.NewRequest(http.MethodGet, *url, nil)
		if *h2Connections < 1 || *h2Connections > *concurrency || *mode != "load" || *fixed ||
			err != nil || req.URL.Scheme != "https" || req.URL.Hostname() == "" || req.URL.User != nil {
			panic("HTTP/2 requires HTTPS load mode with one to -concurrency connections")
		}
	}
 body:=bytes.Repeat([]byte("b"),*responseBytes)
 if *mode=="origin" {http.Handle("/",fixedSizeOrigin(body));if err:=serveFixtureOrigin(*addr);err!=nil{panic(err)};return}
 transport:=&http.Transport{MaxIdleConns:*concurrency,MaxIdleConnsPerHost:*concurrency,MaxConnsPerHost:*concurrency,DisableCompression:true,Proxy:nil}
 client:=&http.Client{Transport:transport,Timeout:10*time.Second}
	var h2Dials atomic.Int64
	clients := []*http.Client{client}
	if *h2Connections > 0 {
		roots := benchmarkRoots(*caFile, "HTTP/2")
		clients = make([]*http.Client, *h2Connections)
		for i := range clients {
			clients[i] = newHTTP2Client(roots, &h2Dials)
		}
	}
	var fetchErrors, bodyErrors, statusErrors, payloadErrors, protocolErrors atomic.Int64
	bufferPool := sync.Pool{New: func() any {
		buffer := make([]byte, len(body))
		return &buffer
	}}
	request := func(lane int) bool {
		r, err := clients[lane%len(clients)].Get(*url)
		if err != nil {
			fetchErrors.Add(1)
			return false
		}
		if *h2Connections > 0 && (r.ProtoMajor != 2 || r.TLS == nil || r.TLS.Version != tls.VersionTLS13 || r.TLS.NegotiatedProtocol != "h2") {
			r.Body.Close()
			protocolErrors.Add(1)
			return false
		}
		var matches bool
		if *reuseBody {
			buffer := bufferPool.Get().(*[]byte)
			matches, err = verifyFixedBody(r.Body, *buffer, body)
			bufferPool.Put(buffer)
		} else {
			var data []byte
			data, err = io.ReadAll(r.Body)
			matches = bytes.Equal(data, body)
		}
		r.Body.Close()
		if err != nil {
			bodyErrors.Add(1)
			return false
		}
		if r.StatusCode != http.StatusOK {
			statusErrors.Add(1)
			return false
		}
		if !matches {
			payloadErrors.Add(1)
			return false
		}
		return true
	}
	if *fixed && (*rate == 0 || *total < *concurrency) {
		panic("fixed connections require paced requests and a request for every worker")
	}
	var lanes []*directHTTPConn
	var fixedCipher uint16
	if *fixed {
		req, err := http.NewRequest(http.MethodGet, *url, nil)
		if err != nil || (req.URL.Scheme != "http" && req.URL.Scheme != "https") || req.URL.Hostname() == "" || req.URL.User != nil {
			panic("fixed connections require an HTTP or HTTPS URL")
		}
		secure := req.URL.Scheme == "https"
		if *fixedCA != "" && !secure {
			panic("-fixed-ca-file requires an HTTPS URL")
		}
		var config *tls.Config
		if secure {
			config = &tls.Config{
				ServerName: req.URL.Hostname(), RootCAs: benchmarkRoots(*fixedCA, "HTTPS"),
				MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13, NextProtos: []string{"http/1.1"},
			}
		}
		var wire bytes.Buffer
		if err := req.Write(&wire); err != nil {
			panic("invalid request for fixed connections")
		}
		port := req.URL.Port()
		if port == "" {
			port = "80"
			if secure {
				port = "443"
			}
		}
		address := net.JoinHostPort(req.URL.Hostname(), port)
		for i := 0; i < *concurrency; i++ {
			conn, err := net.DialTimeout("tcp", address, 3*time.Second)
			if err != nil {
				panic(err)
			}
			defer conn.Close()
			if err := conn.SetDeadline(time.Now().Add(10 * time.Second)); err != nil {
				panic(err)
			}
			if secure {
				wrapped := tls.Client(conn, config)
				if err := wrapped.Handshake(); err != nil {
					log.Fatal(err)
				}
				state := wrapped.ConnectionState()
				if state.NegotiatedProtocol != "" && state.NegotiatedProtocol != "http/1.1" {
					log.Fatalf("unexpected TLS application protocol %q", state.NegotiatedProtocol)
				}
				if fixedCipher != 0 && state.CipherSuite != fixedCipher {
					log.Fatal("fixed HTTPS connections negotiated different cipher suites")
				}
				fixedCipher = state.CipherSuite
				conn = wrapped
			}
			lanes = append(lanes, &directHTTPConn{conn: conn, reader: bufio.NewReaderSize(conn, 4096), payload: make([]byte, len(body)), wire: wire.Bytes()})
		}
		for i := 0; i < *warmup; i++ {
			if err := lanes[i%len(lanes)].exchange(body); err != nil {
				panic(err)
			}
		}
	} else {
		for i := 0; i < *warmup; i++ {
			if !request(i) {
				panic("warmup response failed")
			}
		}
	}
	if *rate > 0 || *h2Connections > 0 {
		// Establish concurrent demand before the schedule. This is an additional
		// preparation phase, not a claim that every connection was reused.
		var prepared sync.WaitGroup
		var preparationFailed atomic.Bool
		for i := 0; i < *concurrency; i++ {
			prepared.Add(1)
			go func(i int) {
				defer prepared.Done()
				if *fixed {
					if err := lanes[i].exchange(body); err != nil {
						preparationFailed.Store(true)
					}
			} else if !request(i) {
					preparationFailed.Store(true)
				}
			}(i)
		}
		prepared.Wait()
		if preparationFailed.Load() {
			panic("concurrent preparation failed")
		}
	}
 var pacingTimers []requestDeadlineTimer
 if *kernelPacing {
  for i:=0;i<*concurrency;i++ {
   timer,err:=openRequestDeadlineTimer();if err!=nil{panic(err)}
   defer timer.close()
   pacingTimers=append(pacingTimers,timer)
  }
 }
 var next,failed atomic.Int64;var wg sync.WaitGroup
 durations:=make([]int64,*total)
 var queue,scheduled []int64
 if *rate>0 {queue=make([]int64,*total);scheduled=make([]int64,*total)}
 // Resource measurement excludes warmup/preparation and timing serialization.
 if *windowControl!="" {control("begin")}
	begin := time.Now()
	for i := 0; i < *concurrency; i++ {
		wg.Add(1)
		go func(lane int) {
			defer wg.Done()
			if *fixed {
				deadline := begin.Add(time.Duration(*total)*time.Second/time.Duration(*rate) + 10*time.Second)
				if err := lanes[lane].conn.SetDeadline(deadline); err != nil {
					panic(err)
				}
			}
			for assigned := int64(lane); ; assigned += int64(*concurrency) {
				index := assigned
				if !*fixed {
					index = next.Add(1) - 1
				}
				if index >= int64(*total) {
					return
				}
				var deadline time.Time
				if *rate > 0 {
					// Split quotient/remainder to avoid multiplying the whole index by 1e9.
					offset := time.Duration(index/int64(*rate))*time.Second + time.Duration(index%int64(*rate))*time.Second/time.Duration(*rate)
					deadline = begin.Add(offset)
					if delay := time.Until(deadline); delay > 0 {
						if *kernelPacing {
							if err:=pacingTimers[lane].wait(deadline);err!=nil{panic(err)}
						} else { time.Sleep(delay) }
					}
				}
				start := time.Now()
				if *fixed {
					if err := lanes[lane].exchange(body); err != nil {
						failed.Add(1)
						log.Print(err)
						return
					}
				} else if !request(lane) {
					failed.Add(1)
				}
				end := time.Now()
				durations[index] = end.Sub(start).Nanoseconds()
				if *rate > 0 {
					queue[index] = start.Sub(deadline).Nanoseconds()
					scheduled[index] = end.Sub(deadline).Nanoseconds()
				}
			}
		}(i)
	}
	wg.Wait()
	if *fixed && failed.Load() != 0 {
		os.Exit(1)
	}
	elapsedDuration := time.Since(begin)
	elapsed := elapsedDuration.Seconds()
 var window map[string]any
 if *windowControl!="" {
  payload:=control("end");var ok bool;window,ok=payload["window"].(map[string]any);if !ok{panic("missing measurement window")}
 }
 if *timingsFile!="" {
  file,err:=os.Create(*timingsFile);if err!=nil{panic("cannot create timing evidence")}
  evidence:=map[string]any{"requests":*total,"rate":*rate,"elapsed_ns":elapsedDuration.Nanoseconds(),"service_ns":durations,"queue_ns":queue,"scheduled_ns":scheduled,"index_order":true,"resource_window_already_ended":*windowControl!=""}
  err=json.NewEncoder(file).Encode(evidence);closeErr:=file.Close();if err!=nil || closeErr!=nil{panic("cannot save timing evidence")}
 }
 sort.Slice(durations,func(i,j int)bool{return durations[i]<durations[j]})
 percentile:=func(p float64)float64{return float64(durations[int(float64(len(durations)-1)*p)])/1e6}
 result:=map[string]any{"requests":*total,"concurrency":*concurrency,"warmup_requests":*warmup,"response_bytes":len(body),"http":"HTTP/1.1 keep-alive, no TLS","errors":failed.Load(),"fetch_errors":fetchErrors.Load(),"body_errors":bodyErrors.Load(),"status_errors":statusErrors.Load(),"payload_errors":payloadErrors.Load(),"seconds":elapsed,"requests_per_second":float64(*total)/elapsed,"p50_ms":percentile(.50),"p95_ms":percentile(.95),"p99_ms":percentile(.99),"max_ms":float64(durations[len(durations)-1])/1e6}
 if *rate>0 {
  result["pacing_timer"]="go-time-sleep"
  if *kernelPacing {result["pacing_timer"]="linux-timerfd-monotonic";result["pacing_timerfd_count"]=len(pacingTimers)}
  sort.Slice(queue,func(i,j int)bool{return queue[i]<queue[j]})
  sort.Slice(scheduled,func(i,j int)bool{return scheduled[i]<scheduled[j]})
  rank99:=(len(scheduled)*99+99)/100-1
  result["load_mode"]="fixed absolute schedule, bounded workers; queue included"
  result["offered_requests_per_second"]=*rate
  result["offered_schedule_seconds"]=float64(*total)/float64(*rate)
  result["concurrent_preparation_requests"]=*concurrency
  result["queue_p99_ms"]=float64(queue[rank99])/1e6
  result["scheduled_p99_ms"]=float64(scheduled[rank99])/1e6
  result["scheduled_max_ms"]=float64(scheduled[len(scheduled)-1])/1e6
  result["service_p99_ms"]=float64(durations[rank99])/1e6
 }
	if *fixed {
		result["fixed_tcp_connections"] = len(lanes)
		if fixedCipher != 0 {
			result["http"] = "HTTP/1.1 keep-alive, TLS 1.3"
			result["tls_cipher"] = tls.CipherSuiteName(fixedCipher)
		}
		result["load_mode"] = "fixed absolute schedule, one outstanding request per TCP connection; queue included"
	}
 if *windowControl!="" {result["external_server_window"]=window}
	if *h2Connections > 0 {
		result["http"] = "HTTP/2 multiplexing, TLS 1.3"
		result["h2_connections"] = *h2Connections
		result["tcp_connections_opened"] = h2Dials.Load()
		result["protocol_errors"] = protocolErrors.Load()
		result["concurrent_preparation_requests"] = *concurrency
	}
	json.NewEncoder(os.Stdout).Encode(result)
	if failed.Load() != 0 || (*h2Connections > 0 && h2Dials.Load() != int64(*h2Connections)) {
		os.Exit(1)
	}
}

func fixedSizeOrigin(body []byte) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/octet-stream")
		w.Header().Set("Content-Length", strconv.Itoa(len(body)))
		_, _ = w.Write(body)
	})
}

func benchmarkRoots(path, protocol string) *x509.CertPool {
	if path == "" {
		return nil
	}
	pem, err := os.ReadFile(path)
	if err != nil {
		log.Fatal(err)
	}
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(pem) {
		log.Fatalf("%s trust bundle contains no certificates", protocol)
	}
	return roots
}

func verifyFixedBody(body io.Reader, buffer, expected []byte) (bool, error) {
	if _, err := io.ReadFull(body, buffer); err != nil {
		return false, err
	}
	var extra [1]byte
	if n, err := io.ReadFull(body, extra[:]); n != 0 || err != io.EOF {
		if err != nil && err != io.EOF {
			return false, err
		}
		return false, nil
	}
	return bytes.Equal(buffer, expected), nil
}

func newHTTP2Client(roots *x509.CertPool, dials *atomic.Int64) *http.Client {
	dialer := net.Dialer{Timeout: 3 * time.Second}
	protocols := new(http.Protocols)
	protocols.SetHTTP2(true)
	transport := &http.Transport{
		Protocols:           protocols,
		HTTP2:               &http.HTTP2Config{StrictMaxConcurrentRequests: true},
		TLSClientConfig:     &tls.Config{MinVersion: tls.VersionTLS13, MaxVersion: tls.VersionTLS13, RootCAs: roots},
		DisableCompression:  true,
		MaxConnsPerHost:     1,
		TLSHandshakeTimeout: 3 * time.Second,
		DialContext: func(ctx context.Context, network, address string) (net.Conn, error) {
			conn, err := dialer.DialContext(ctx, network, address)
			if err == nil {
				dials.Add(1)
			}
			return conn, err
		},
	}
	return &http.Client{
		Transport: transport,
		Timeout:   10 * time.Second,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
}

type directHTTPConn struct {
	conn    net.Conn
	reader  *bufio.Reader
	payload []byte
	wire    []byte
}

func (c *directHTTPConn) exchange(want []byte) error {
	if _, err := c.conn.Write(c.wire); err != nil {
		return err
	}
	response, err := http.ReadResponse(c.reader, nil)
	if err != nil {
		return err
	}
	if response.Proto != "HTTP/1.1" || response.StatusCode != 200 || response.Close ||
		response.ContentLength != int64(len(want)) || len(response.TransferEncoding) != 0 {
		return fmt.Errorf("expected HTTP/1.1 status 200, keep-alive and Content-Length %d", len(want))
	}
	if _, err := io.ReadFull(response.Body, c.payload); err != nil {
		return err
	}
	if err := response.Body.Close(); err != nil {
		return err
	}
	if !bytes.Equal(c.payload, want) {
		return fmt.Errorf("unexpected HTTP response body")
	}
	return nil
}

func serveFixtureOrigin(address string) error {
    const unixPrefix = "unix/"
    if !strings.HasPrefix(address, unixPrefix) {
        return http.ListenAndServe(address, nil)
    }
    path := strings.TrimPrefix(address, unixPrefix)
    if !strings.HasPrefix(path, "/") {
        return fmt.Errorf("origin Unix path must be absolute")
    }
    listener, err := net.Listen("unix", path)
    if err != nil { return err }
    defer listener.Close()
    return http.Serve(listener, nil)
}
