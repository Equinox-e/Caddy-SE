// h2-origin serves the same response body as the existing benchmark origin.
package main

import (
	"bytes"
	"flag"
	"log"
	"net"
	"net/http"
	"strconv"
	"time"
)

func main() {
	addr := flag.String("addr", "127.0.0.1:22019", "private loopback origin address")
	unixSocket := flag.String("unix-socket", "", "listen on a private Unix domain socket")
	size := flag.Int("response-bytes", 1024, "payload size")
	flag.Parse()
	if *size <= 0 {
		log.Fatal("response size must be positive")
	}
	body := bytes.Repeat([]byte{'b'}, *size)
	contentLength := strconv.Itoa(len(body))
	protocols := new(http.Protocols)
	protocols.SetUnencryptedHTTP2(true)

	server := http.Server{
		Addr:              *addr,
		Protocols:         protocols,
		ReadHeaderTimeout: 5 * time.Second,
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if r.ProtoMajor != 2 {
				http.Error(w, "HTTP/2 required", http.StatusHTTPVersionNotSupported)
				return
			}
			w.Header().Set("Content-Type", "application/octet-stream")
			w.Header().Set("Content-Length", contentLength)
			_, _ = w.Write(body)
		}),
	}
	if *unixSocket == "" {
		log.Fatal(server.ListenAndServe())
	}
	listener, err := net.Listen("unix", *unixSocket)
	if err != nil {
		log.Fatal(err)
	}
	log.Fatal(server.Serve(listener))
}
