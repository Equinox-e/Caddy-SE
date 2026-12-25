// probe compares two loopback proxies with the same HTTP/2 streams and fixture.
package main

import (
	"bytes"
	"context"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptrace"
	"os"
	"os/signal"
	"sort"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

var (
	payload   = bytes.Repeat([]byte("h2c!"), 4096)
	grpcFrame = append([]byte{0, 0, 0, 64, 0}, payload...)
)

const shortPostStageHeader = "X-Se-Lab-Post-Stage"

var dumpPostStages bool

func fixture(w http.ResponseWriter, r *http.Request) {
	if r.ProtoMajor != 2 {
		http.Error(w, "expected h2c", 505)
		return
	}
	if r.Method == http.MethodPost && r.Header.Get("Content-Type") == streamContentType {
		streamFixture(w, r)
		return
	}
	if r.Header.Get("Content-Type") == "application/grpc" {
		message, err := io.ReadAll(io.LimitReader(r.Body, int64(len(grpcFrame)+1)))
		if err != nil || !bytes.Equal(message, grpcFrame) {
			http.Error(w, "invalid fixture frame", 400)
			return
		}
		w.Header().Set("Content-Type", "application/grpc")
		w.Header().Set("Trailer", "Grpc-Status")
		_, _ = w.Write(message)
		w.Header().Set("Grpc-Status", "0")
		return
	}
	switch r.Method {
	case http.MethodPost:
		trace := r.Header.Get(shortPostStageHeader) == "1"
		var entered int64
		if trace {
			entered, _ = streamTick()
		}
		data, err := io.ReadAll(io.LimitReader(r.Body, int64(len(payload)+1)))
		if err != nil || !bytes.Equal(data, payload) {
			http.Error(w, "invalid fixture upload", 400)
			return
		}
		if trace {
			verified, _ := streamTick()
			w.Header().Set(shortPostStageHeader, strconv.FormatInt(entered, 10)+","+strconv.FormatInt(verified, 10))
		}
		w.WriteHeader(200)
	case http.MethodGet:
		_, _ = w.Write(payload)
	default:
		w.WriteHeader(405)
	}
}

type timings []int64

func (t timings) summary() map[string]int64 {
	sort.Slice(t, func(i, j int) bool { return t[i] < t[j] })
	return map[string]int64{"count": int64(len(t)), "p50_us": t[(50*len(t)-1)/100], "p99_us": t[(99*len(t)-1)/100]}
}

type observation struct {
	total, headers, body int64
	postStages           [4]int64
}

func verify(client *http.Client, method, url string, request, response []byte, grpc bool) (observation, error) {
	r, err := http.NewRequest(method, url, bytes.NewReader(request))
	if err != nil {
		return observation{}, err
	}
	if grpc {
		r.Header.Set("Content-Type", "application/grpc")
		r.Header.Set("TE", "trailers")
	}
	trace := dumpPostStages && method == http.MethodPost && !grpc
	var postStages [4]int64
	if trace {
		r.Header.Set(shortPostStageHeader, "1")
		postStages[0], err = streamTick()
		if err != nil {
			return observation{}, err
		}
	}
	started := time.Now()
	resp, err := client.Do(r)
	if err != nil {
		return observation{}, err
	}
	defer resp.Body.Close()
	headers := time.Now()
	if trace {
		postStages[3], err = streamTick()
		entry, end, ok := strings.Cut(resp.Header.Get(shortPostStageHeader), ",")
		entered, entryErr := strconv.ParseInt(entry, 10, 64)
		verified, endErr := strconv.ParseInt(end, 10, 64)
		if err != nil || !ok || entryErr != nil || endErr != nil ||
			entered < postStages[0] || verified < entered || verified > postStages[3] {
			return observation{}, fmt.Errorf("invalid short POST stage stamps")
		}
		postStages[1], postStages[2] = entered, verified
	}
	body, err := io.ReadAll(io.LimitReader(resp.Body, int64(len(response)+1)))
	if err != nil {
		return observation{}, err
	}
	if resp.StatusCode != 200 || resp.ProtoMajor != 2 || !bytes.Equal(body, response) || (grpc && resp.Trailer.Get("Grpc-Status") != "0") {
		return observation{}, fmt.Errorf("unexpected status=%d proto=%s body=%d trailer=%q", resp.StatusCode, resp.Proto, len(body), resp.Trailer.Get("Grpc-Status"))
	}
	finished := time.Now()
	return observation{finished.Sub(started).Microseconds(), headers.Sub(started).Microseconds(), finished.Sub(headers).Microseconds(), postStages}, nil
}

type phases struct{ total, headers, body timings }

type tracedTransport struct {
	*http.Transport
	trace *httptrace.ClientTrace
}

func (t tracedTransport) RoundTrip(request *http.Request) (*http.Response, error) {
	ctx := httptrace.WithClientTrace(request.Context(), t.trace)
	return t.Transport.RoundTrip(request.WithContext(ctx))
}

func (p *phases) add(o observation) {
	p.total = append(p.total, o.total)
	p.headers = append(p.headers, o.headers)
	p.body = append(p.body, o.body)
}

func (p *phases) summary() map[string]any {
	values := make(map[string]any)
	for k, v := range p.total.summary() {
		values[k] = v
	}
	values["headers"] = p.headers.summary()
	values["body"] = p.body.summary()
	return values
}

func measureRequests(client *http.Client, base, xhttpPath, grpcPath string, xhttpOnly bool, rate, count int, start time.Time) (map[string]any, error) {
	var grpc, upload, download phases
	var postStages [][4]int64
	if dumpPostStages {
		postStages = make([][4]int64, 0, count)
	}
	requests := []struct {
		method, path string
		in, out      []byte
		grpc         bool
		samples      *phases
	}{
		{http.MethodPost, grpcPath, grpcFrame, grpcFrame, true, &grpc},
		{http.MethodPost, xhttpPath + "/session/1", payload, nil, false, &upload},
		{http.MethodGet, xhttpPath + "/session", nil, payload, false, &download},
	}
	for i := 0; i < count; i++ {
		time.Sleep(time.Until(start.Add(time.Duration(i) * time.Second / time.Duration(rate))))
		for _, request := range requests {
			if request.grpc && xhttpOnly {
				continue
			}
			observed, err := verify(client, request.method, base+request.path, request.in, request.out, request.grpc)
			if err != nil {
				return nil, err
			}
			request.samples.add(observed)
			if observed.postStages[0] != 0 {
				postStages = append(postStages, observed.postStages)
			}
		}
	}
	summary := map[string]any{
		"xhttp_upload": upload.summary(), "xhttp_download": download.summary(),
		"verified_bytes": count * len(payload) * 2, "elapsed_us": time.Since(start).Microseconds(),
	}
	if dumpPostStages {
		summary["xhttp_post_stages_ns"] = postStages
	}
	if !xhttpOnly {
		summary["grpc"] = grpc.summary()
		summary["verified_bytes"] = count * (len(grpcFrame)*2 + len(payload)*2)
	}
	return summary, nil
}

func main() {
	fixtureAddr := flag.String("fixture", "", "start an HTTP/2 cleartext fixture at this address")
	proxy := flag.String("proxy", "", "loopback proxy host:port")
	grpcPath := flag.String("grpc-path", "/grpc/Sync", "fixture gRPC method path")
	xhttpPath := flag.String("xhttp-path", "/transport.js", "fixture XHTTP base path")
	rate := flag.Int("rate", 10, "triplets per second")
	seconds := flag.Int("seconds", 15, "duration in seconds")
	xhttpOnly := flag.Bool("xhttp-only", false, "measure just the upload and download paths")
	streamOne := flag.Bool("stream-one", false, "measure bidirectional data on a single open XHTTP-style POST")
	mixedPackets := flag.Bool("mixed-packets", false, "send packet-up pairs on the same HTTP/2 connection while streaming")
	packetOffset := flag.Duration("mixed-packet-offset", 0, "delay each mixed packet-up pair from its matching stream block")
	flag.BoolVar(&dumpPostStages, "short-post-stages", false, "save synthetic POST stage stamps after the run")
	flag.Parse()
	if dumpPostStages && (*fixtureAddr != "" || *rate < 1 || *rate > 100 || *seconds < 1 || *seconds > 120 || *rate**seconds > 12000 || (*streamOne && !*mixedPackets) || (!*xhttpOnly && !*mixedPackets)) {
		log.Fatal("POST stage samples require bounded XHTTP client load")
	}
	p := new(http.Protocols)
	p.SetUnencryptedHTTP2(true)
	if *fixtureAddr != "" {
		server := &http.Server{Addr: *fixtureAddr, Handler: http.HandlerFunc(fixture), Protocols: p, ReadHeaderTimeout: 2 * time.Second}
		listener, err := net.Listen("tcp", *fixtureAddr)
		if err != nil {
			log.Fatal(err)
		}
		sockets := new(headerSockets)
		dump := make(chan os.Signal, 1)
		signal.Notify(dump, syscall.Signal(10))
		go func() {
			for range dump {
				if err := sockets.dump("ORIGIN_POST_HEADERS"); err != nil {
					log.Print(err)
				}
			}
		}()
		log.Fatal(server.Serve(headerListener{Listener: listener, sockets: sockets}))
	}
	if *proxy == "" || *rate < 1 || *seconds < 1 {
		log.Fatal("a proxy address, positive rate and positive duration are required")
	}
	if *mixedPackets && !*streamOne {
		log.Fatal("-mixed-packets requires -stream-one")
	}
	if *packetOffset < 0 || (*packetOffset > 0 && (!*mixedPackets || *packetOffset >= time.Second/time.Duration(*rate))) {
		log.Fatal("-mixed-packet-offset requires mixed packets and an offset smaller than one period")
	}
	count := *rate * *seconds
	base := "http://" + *proxy
	if *streamOne {
		sockets := new(headerSockets)
		dialer := new(net.Dialer)
		transport := &http.Transport{Protocols: p, DisableCompression: true,
			DialContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
				conn, err := dialer.DialContext(ctx, network, addr)
				if err != nil {
					return nil, err
				}
				return sockets.track(conn, false)
			},
		}
		client := &http.Client{Transport: transport, Timeout: time.Duration(*seconds+6) * time.Second}
		defer client.CloseIdleConnections()
		var result map[string]any
		var err error
		if *mixedPackets {
			transport.MaxConnsPerHost = 1
			var lock sync.Mutex
			connections := make(map[net.Conn]struct{})
			client.Transport = tracedTransport{transport, &httptrace.ClientTrace{GotConn: func(info httptrace.GotConnInfo) {
				lock.Lock()
				connections[info.Conn] = struct{}{}
				lock.Unlock()
			}}}
			result, err = measureMixed(client, base, *xhttpPath, *rate, count, *packetOffset)
			lock.Lock()
			used := len(connections)
			lock.Unlock()
			if err == nil && used != 1 {
				err = fmt.Errorf("mixed benchmark used %d connections", used)
			}
		} else {
			result, err = measureStream(client, base+*xhttpPath+"/", *rate, count, nil)
		}
		if err != nil {
			log.Fatal(err)
		}
		if err := sockets.dump("FRONT_POST_HEADERS"); err != nil {
			log.Fatal(err)
		}
		if err := json.NewEncoder(log.Writer()).Encode(result); err != nil {
			log.Fatal(err)
		}
		return
	}
	client := &http.Client{Transport: &http.Transport{Protocols: p, DisableCompression: true}, Timeout: 2 * time.Second}
	defer client.CloseIdleConnections()
	summary, err := measureRequests(client, base, *xhttpPath, *grpcPath, *xhttpOnly, *rate, count, time.Now())
	if err != nil {
		log.Fatal(err)
	}
	_ = json.NewEncoder(log.Writer()).Encode(summary)
}
