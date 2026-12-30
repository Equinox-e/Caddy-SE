// Exercise session resumption against independent TLS policies in a private namespace.
package main

import (
	"bufio"
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"time"
)

func check(err error) {
	if err != nil {
		panic(err)
	}
}
func exchange(network, addr string, cfg *tls.Config) bool {
	raw, err := net.DialTimeout(network, addr, 2*time.Second)
	check(err)
	defer raw.Close()
	check(raw.SetDeadline(time.Now().Add(3 * time.Second)))
	conn := tls.Client(raw, cfg)
	defer conn.Close()
	check(conn.Handshake())
	_, err = io.WriteString(conn, "GET / HTTP/1.1\r\nHost: vision.test\r\nConnection: close\r\n\r\n")
	check(err)
	response, err := http.ReadResponse(bufio.NewReader(conn), nil)
	check(err)
	defer response.Body.Close()
	body, err := io.ReadAll(io.LimitReader(response.Body, 64))
	check(err)
	st := conn.ConnectionState()
	if string(body) != "unified" || response.StatusCode != 200 || st.NegotiatedProtocol != "http/1.1" || st.Version != cfg.MinVersion || len(st.VerifiedChains) == 0 {
		panic("invalid HTTP/TLS state")
	}
	return st.DidResume
}
func main() {
	cert, err := os.ReadFile(os.Args[1])
	check(err)
	roots := x509.NewCertPool()
	if !roots.AppendCertsFromPEM(cert) {
		panic("missing lab roots")
	}
	for _, version := range []uint16{tls.VersionTLS12, tls.VersionTLS13} {
		for _, site := range []struct {
			kind, addr string
			resume     bool
		}{{"unix", "/tmp/site/test.sock", os.Args[2] == "default"}, {"tcp", "127.0.0.1:7679", os.Args[2] != "global-off"}} {
			cfg := &tls.Config{ServerName: "vision.test", RootCAs: roots, MinVersion: version, MaxVersion: version,
				NextProtos: []string{"http/1.1"}, ClientSessionCache: tls.NewLRUClientSessionCache(4)}
			first := exchange(site.kind, site.addr, cfg)
			second := exchange(site.kind, site.addr, cfg)
			fmt.Printf("%s %s first=%t resumed=%t\n", site.kind, tls.VersionName(version), first, second)
			if first || second != site.resume {
				panic("unexpected session state")
			}
		}
	}
}
