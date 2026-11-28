package main

import (
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httptrace"
	"os"
	"os/exec"
	"strings"
	"sync/atomic"
	"time"
)

type peerKey struct{}

func check(ok bool, what string) {
	if !ok {
		panic(what)
	}
}

func test() {
	pem, err := os.ReadFile(os.Args[2])
	if err != nil {
		panic(err)
	}
	roots := x509.NewCertPool()
	check(roots.AppendCertsFromPEM(pem), "fixture CA")
	var accepts atomic.Int64
	var seen atomic.Int64
	origin, err := net.Listen("tcp4", "127.0.0.1:22120")
	if err != nil {
		panic(err)
	}
	backend := &http.Server{
		ConnContext: func(ctx context.Context, conn net.Conn) context.Context {
			return context.WithValue(ctx, peerKey{}, accepts.Add(1))
		},
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			seen.Add(1)
			if r.Header.Get("X-Forwarded-For") != "127.0.0.1" ||
				r.Header.Get("X-Forwarded-Proto") != "https" ||
				r.Header.Get("X-Forwarded-Host") != "127.0.0.1:22122" ||
				r.Header.Get("Forwarded") != "" || r.Host != "127.0.0.1:22122" {
				w.WriteHeader(500)
				return
			}
			switch r.URL.Path {
			case "/known-bulk":
				w.Header().Set("X-Origin-Connection", fmt.Sprint(r.Context().Value(peerKey{})))
				w.Header().Set("Content-Length", "524288")
				fmt.Fprint(w, strings.Repeat("b", 524288))
				return
			case "/wide-response":
				w.Header().Set("X-Wide", strings.Repeat("w", 6627))
				w.Header().Set("X-Other", strings.Repeat("m", 7143))
				w.Header().Set("X-Empty", "")
				fmt.Fprint(w, "wide-ok")
				return
			case "/too-wide-response":
				w.Header().Set("X-Too-Wide", strings.Repeat("w", 17000))
				return
			case "/write", "/held-headers":
				body, err := io.ReadAll(r.Body)
				if err != nil || r.Proto != "HTTP/1.1" || len(r.TransferEncoding) != 0 ||
					r.ContentLength != int64(len(body)) {
					w.WriteHeader(500)
					return
				}
				if r.URL.Path == "/held-headers" && r.Header.Get("X-Dynamic-Fixture") != "held-original-"+strings.Repeat("a", 256) {
					w.WriteHeader(500)
					return
				}
				w.Header().Set("X-Origin-Connection", fmt.Sprint(r.Context().Value(peerKey{})))
				w.Header().Set("Content-Length", fmt.Sprint(len(r.Method)+1+len(body)))
				fmt.Fprintf(w, "%s:%s", r.Method, body)
				return
			case "/hang":
				time.Sleep(8 * time.Second)
				fmt.Fprint(w, "too-late")
				return
			case "/chunked":
				fmt.Fprint(w, "chunk-one,")
				w.(http.Flusher).Flush()
				time.Sleep(10 * time.Millisecond)
				fmt.Fprint(w, "chunk-two")
				return
			case "/large":
				fmt.Fprint(w, strings.Repeat("p", 65537))
				return
			case "/split", "/close", "/short", "/split-spill":
				conn, writer, err := w.(http.Hijacker).Hijack()
				if err != nil {
					panic(err)
				}
				defer conn.Close()
				switch r.URL.Path {
				case "/split":
					fmt.Fprint(writer, "HTTP/1.1 200 OK\r\nConnect")
					writer.Flush()
					time.Sleep(10 * time.Millisecond)
					fmt.Fprint(writer, "ion: close\r\nContent-Length: 13\r\nX-Parts: split-value\r\n\r\nsplit-payload")
				case "/split-spill":
					fmt.Fprint(writer, "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 8\r\nX-Split: "+strings.Repeat("s", 577))
					writer.Flush()
					time.Sleep(10 * time.Millisecond)
					fmt.Fprint(writer, strings.Repeat("s", 7633)+"\r\nX-Tiny: yes\r\n\r\nspill-ok")
				case "/close":
					fmt.Fprint(writer, "HTTP/1.1 200 OK\r\nConnection: close\r\n\r\nby-eof")
				case "/short":
					fmt.Fprint(writer, "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 20\r\n\r\nshort")
					writer.Flush()
					time.Sleep(80 * time.Millisecond)
				}
				writer.Flush()
				return
			}
			w.Header().Set("X-Origin-Connection", fmt.Sprint(r.Context().Value(peerKey{})))
			if r.URL.Path == "/slow" {
				time.Sleep(300 * time.Millisecond)
			}
			if r.URL.Path == "/missing" {
				w.WriteHeader(404)
			}
			fmt.Fprint(w, r.URL.RequestURI())
		}),
	}
	go backend.Serve(origin)
	defer backend.Close()
	cmd := exec.Command("/usr/bin/taskset", "-c", "5", os.Args[1], "22122", "22120", os.Args[2], os.Args[3])
	cmd.Stderr = os.Stderr
	if err := cmd.Start(); err != nil {
		panic(err)
	}
	defer func() { cmd.Process.Kill(); cmd.Wait() }()
	for i := 0; ; i++ {
		conn, err := net.DialTimeout("tcp", "127.0.0.1:22122", 100*time.Millisecond)
		if err == nil {
			conn.Close()
			break
		}
		check(i < 40, "proxy readiness")
		time.Sleep(25 * time.Millisecond)
	}
	protocols := new(http.Protocols)
	protocols.SetHTTP2(true)
	tr := &http.Transport{MaxConnsPerHost: 1, Protocols: protocols, TLSClientConfig: &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS13}}
	defer tr.CloseIdleConnections()
	client := &http.Client{Transport: tr, Timeout: 7 * time.Second}
	base := "https://127.0.0.1:22122"
	request := func(ctx context.Context, method, path string, body io.Reader) (int, string, string, error) {
		req, err := http.NewRequestWithContext(ctx, method, base+path, body)
		if err != nil {
			return 0, "", "", err
		}
		req.Header.Set("X-Forwarded-For", "192.0.2.123")
		req.Header.Set("X-Forwarded-Proto", "http")
		req.Header.Set("X-Forwarded-Host", "wrong.example")
		req.Header.Set("Forwarded", "for=192.0.2.123")
		if path == "/held-headers" {
			req.Header.Set("X-Dynamic-Fixture", "held-original-"+strings.Repeat("a", 256))
		}
		if strings.HasPrefix(path, "/evict-hpack/") {
			req.Header.Set("X-Dynamic-Fixture", path+strings.Repeat("b", 256))
		}
		if path == "/write-expect" {
			req.Header.Set("Expect", "100-continue")
		}
		if path == "/write-trailers" {
			req.Trailer = http.Header{"X-Upload-Check": []string{"complete"}}
		}
		resp, err := client.Do(req)
		if err != nil {
			return 0, "", "", err
		}
		defer resp.Body.Close()
		check(resp.ProtoMajor == 2 && resp.TLS.Version == tls.VersionTLS13, "wrong protocol")
		if path == "/wide-response" {
			check(resp.Header.Get("X-Wide") == strings.Repeat("w", 6627) && resp.Header.Get("X-Other") == strings.Repeat("m", 7143) && len(resp.Header.Values("X-Empty")) == 1, "wide response header values")
		}
		if path == "/split-spill" {
			check(resp.Header.Get("X-Split") == strings.Repeat("s", 8210) && resp.Header.Get("X-Tiny") == "yes", "fragmented close response headers")
		}
		result, err := io.ReadAll(resp.Body)
		return resp.StatusCode, string(result), resp.Header.Get("X-Origin-Connection"), err
	}
	bg := context.Background()
	for i := 0; i < 24; i++ {
		path := fmt.Sprintf("/test?q=%d", i)
		status, body, id, err := request(bg, "GET", path, nil)
		check(err == nil && status == 200 && body == path && id == "1", fmt.Sprintf("reuse/payload: %v %d %q #%s", err, status, body, id))
	}
	for i := 0; i < 3; i++ {
		status, body, id, err := request(bg, "GET", "/known-bulk", nil)
		check(err == nil && status == 200 && body == strings.Repeat("b", 524288) && id == "1", "known bulk reused origin")
		status, body, id, err = request(bg, "GET", "/after-bulk", nil)
		check(err == nil && status == 200 && body == "/after-bulk" && id == "1", "small response after bulk on same origin")
		status, body, id, err = request(bg, "HEAD", "/known-bulk", nil)
		check(err == nil && status == 200 && body == "" && id == "1", "HEAD after bulk on same origin")
	}
	fmt.Println("bulk_small_head_origin_reuse_passed=true")
	status, body, _, err := request(bg, "GET", "/missing", nil)
	check(err == nil && status == 404 && body == "/missing", "origin status")
	status, body, _, err = request(bg, "HEAD", "/head", nil)
	check(err == nil && status == 200 && body == "", "HEAD")
	for _, method := range []string{"POST", "PUT", "PATCH", "DELETE"} {
		status, response, id, err := request(bg, method, "/write", strings.NewReader("\x00payload\xff"))
		check(err == nil && status == 200 && response == method+":\x00payload\xff" && id == "1", "write or origin reuse failed")
	}
	largeRequest := strings.Repeat("x", 65536)
	status, body, _, err = request(bg, "POST", "/write", struct{ io.Reader }{strings.NewReader(largeRequest)})
	check(err == nil && status == 200 && body == "POST:"+largeRequest, "request without content-length")
	status, body, _, err = request(bg, "POST", "/write", nil)
	check(err == nil && status == 200 && body == "POST:", "empty write")
	before := seen.Load()
	status, _, _, err = request(bg, "POST", "/write", strings.NewReader(largeRequest+"x"))
	check(err == nil && status == 413 && seen.Load() == before, "oversize upload reached origin")
	status, _, _, err = request(bg, "POST", "/write-expect", strings.NewReader("upload"))
	check(err == nil && status == 417 && seen.Load() == before, "Expect reached origin")
	status, _, _, err = request(bg, "POST", "/write-trailers", struct{ io.Reader }{strings.NewReader("upload")})
	check(err == nil && status == 400 && seen.Load() == before, "upload with trailers reached origin")
	status, _, _, err = request(bg, "GET", "/write", strings.NewReader("upload"))
	check(err == nil && status == 400 && seen.Load() == before, "GET with body reached origin")
	uploadCtx, cancelUpload := context.WithCancel(bg)
	reader, writer := io.Pipe()
	attempted := make(chan error, 1)
	go func() {
		_, _, _, err := request(uploadCtx, "POST", "/write", reader)
		attempted <- err
	}()
	started := make(chan error, 1)
	go func() {
		_, err := writer.Write([]byte("partial upload"))
		started <- err
	}()
	select {
	case err := <-started:
		check(err == nil, "write to open upload")
	case <-time.After(time.Second):
		panic("upload did not start")
	}
	cancelUpload()
	writer.CloseWithError(context.Canceled)
	select {
	case err := <-attempted:
		check(err != nil && seen.Load() == before, "cancelled upload reached origin")
	case <-time.After(time.Second):
		panic("upload cancellation timed out")
	}
	status, body, _, err = request(bg, "POST", "/write", strings.NewReader("retry"))
	check(err == nil && status == 200 && body == "POST:retry", "session after cancelled upload")
	uploadReader, uploadWriter := io.Pipe()
	uploadHeaderSent := make(chan string, 1)
	hold := httptrace.WithClientTrace(bg, &httptrace.ClientTrace{
		GotConn: func(info httptrace.GotConnInfo) { uploadHeaderSent <- info.Conn.LocalAddr().String() },
	})
	uploadDone := make(chan bool, 1)
	go func() {
		status, response, _, err := request(hold, "POST", "/held-headers", uploadReader)
		uploadDone <- err == nil && status == 200 && response == "POST:held-body"
	}()
	firstByteWritten := make(chan error, 1)
	go func() { _, err := uploadWriter.Write([]byte("held-")); firstByteWritten <- err }()
	var heldAddr string
	select {
	case heldAddr = <-uploadHeaderSent:
	case <-time.After(time.Second):
		panic("held upload did not obtain a connection")
	}
	select {
	case err := <-firstByteWritten:
		check(err == nil, "partial held upload")
	case <-time.After(time.Second):
		panic("held upload did not start")
	}
	for i := 0; i < 40; i++ {
		path := fmt.Sprintf("/evict-hpack/%d", i)
		sameConnection := httptrace.WithClientTrace(bg, &httptrace.ClientTrace{
			GotConn: func(info httptrace.GotConnInfo) {
				check(info.Conn.LocalAddr().String() == heldAddr, "HPACK churn changed connection")
			},
		})
		status, response, _, err := request(sameConnection, "GET", path, nil)
		check(err == nil && status == 200 && response == path, "HPACK churn request")
	}
	_, err = uploadWriter.Write([]byte("body"))
	check(err == nil, "finish held upload")
	uploadWriter.Close()
	select {
	case valid := <-uploadDone:
		check(valid, "held header changed after HPACK churn")
	case <-time.After(time.Second):
		panic("held upload response timed out")
	}
	fmt.Println("held_header_hpack_churn_passed=true")
	ctx, cancel := context.WithTimeout(bg, 60*time.Millisecond)
	_, _, _, err = request(ctx, "GET", "/slow", nil)
	cancel()
	check(err != nil, "cancelled stream")
	status, body, _, err = request(bg, "GET", "/after", nil)
	check(err == nil && status == 200 && body == "/after", "session after reset")
	time.Sleep(350 * time.Millisecond)
	status, body, _, err = request(bg, "GET", "/again", nil)
	check(err == nil && status == 200 && body == "/again", "session after late origin response")
	for _, tc := range []struct {
		path, body string
		status     int
	}{
		{"/chunked", "chunk-one,chunk-two", 200}, {"/split", "split-payload", 200},
		{"/close", "by-eof", 200}, {"/large", strings.Repeat("p", 65537), 200},
	} {
		status, body, _, err := request(bg, "GET", tc.path, nil)
		check(err == nil && status == tc.status && body == tc.body, fmt.Sprintf("framing %s: %v %d %q", tc.path, err, status, body))
	}
	status, _, _, err = request(bg, "GET", "/short", nil)
	check(status == 200 && err != nil && strings.Contains(err.Error(), "INTERNAL_ERROR"),
		fmt.Sprintf("truncated response must reset the stream: %d %v", status, err))
	status, body, _, err = request(bg, "GET", "/after-framing", nil)
	check(err == nil && status == 200 && body == "/after-framing", "session after bad origin framing")
	start := time.Now()
	status, body, _, err = request(bg, "GET", "/hang", nil)
	took := time.Since(start)
	check(err == nil && status == 502 && body == "" && took >= 4900*time.Millisecond && took < 6500*time.Millisecond,
		fmt.Sprintf("origin deadline: %v %d %q %s", err, status, body, took))
	status, body, _, err = request(bg, "GET", "/after-timeout", nil)
	check(err == nil && status == 200 && body == "/after-timeout", "session after upstream timeout")
	h1 := new(http.Protocols)
	h1.SetHTTP1(true)
	control := &http.Client{Transport: &http.Transport{Protocols: h1, TLSClientConfig: &tls.Config{RootCAs: roots}}, Timeout: 3 * time.Second}
	if resp, err := control.Get(base + "/test"); err == nil {
		resp.Body.Close()
		panic("unexpected HTTP/1 protocol fallback")
	}
	check(accepts.Load() <= 8, "connection churn")
	json.NewEncoder(os.Stdout).Encode(map[string]any{
		"different_paths_and_queries": true, "proxy_headers": true, "sequential_requests_on_one_upstream": 24,
		"origin_status_and_head": true, "bounded_request_bodies": true, "oversized_and_invalid_uploads_rejected": true, "cancelled_upload_kept_session": true, "late_reply_after_reset": true,
		"origin_deadline": true, "origin_response_framing": true, "h1_alpn_rejected": true, "upstream_tcp_accepts": accepts.Load(), "upstream_requests": seen.Load(),
	})
	status, body, _, err = request(bg, "GET", "/wide-response", nil)
	check(err == nil && status == 200 && body == "wide-ok", "wide keepalive origin headers")
	status, body, _, err = request(bg, "GET", "/split-spill", nil)
	check(err == nil && status == 200 && body == "spill-ok", "fragmented wide close response")
	status, body, _, err = request(bg, "GET", "/too-wide-response", nil)
	check(err == nil && status == 502 && body == "", "bounded origin headers")
	status, body, _, err = request(bg, "GET", "/after-overflow", nil)
	check(err == nil && status == 200 && body == "/after-overflow", "reuse HTTP/2 after rejected origin headers")
	fmt.Println("origin_header_storage_checks_passed=true")

}
func main() {
	if len(os.Args) != 4 {
		fmt.Fprintf(os.Stderr, "usage: %s PROXY CERT KEY\n", os.Args[0])
		os.Exit(2)
	}
	test()
}
