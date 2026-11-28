package reverseproxy

import (
	"context"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"strconv"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/caddyserver/caddy/v2"
)

// Repeated simultaneous bursts expose connection churn that a serial
// keepalive test misses. Check physical accepts and complete response bodies.
func TestHTTPTransportReusesBurstConnections(t *testing.T) {
	for _, limit := range []int{0, 32} {
		t.Run(strconv.Itoa(limit), func(t *testing.T) {
			const clients, waves = 64, 3
			var accepts atomic.Int64
			var arrived [waves]atomic.Int64
			var release [waves]chan struct{}
			for i := range release {
				release[i] = make(chan struct{})
			}
			server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				wave, err := strconv.Atoi(r.URL.Path[1:])
				if err != nil || wave < 0 || wave >= waves {
					w.WriteHeader(400)
					return
				}
				if arrived[wave].Add(1) == clients {
					close(release[wave])
				}
				select {
				case <-release[wave]:
				case <-r.Context().Done():
					return
				}
				_, _ = io.WriteString(w, "complete-burst-response")
			}))
			server.Config.ConnState = func(_ net.Conn, state http.ConnState) {
				if state == http.StateNew {
					accepts.Add(1)
				}
			}
			server.Start()
			defer server.Close()
			ctx, cancel := caddy.NewContext(caddy.Context{Context: context.Background()})
			defer cancel()
			h := &HTTPTransport{}
			if limit != 0 {
				h.KeepAlive = &KeepAlive{MaxIdleConnsPerHost: limit}
			}
			transport, err := h.NewTransport(ctx)
			if err != nil {
				t.Fatal(err)
			}
			defer transport.CloseIdleConnections()
			client := &http.Client{Transport: transport, Timeout: 10 * time.Second}
			for wave := 0; wave < waves; wave++ {
				var wg sync.WaitGroup
				errors := make(chan error, clients)
				for i := 0; i < clients; i++ {
					wg.Add(1)
					go func() {
						defer wg.Done()
						response, err := client.Get(server.URL + "/" + strconv.Itoa(wave))
						if err != nil {
							errors <- err
							return
						}
						body, err := io.ReadAll(response.Body)
						response.Body.Close()
						if err != nil {
							errors <- err
							return
						}
						if response.StatusCode != 200 || string(body) != "complete-burst-response" {
							errors <- io.ErrUnexpectedEOF
						}
					}()
				}
				wg.Wait()
				close(errors)
				for err := range errors {
					t.Fatal(err)
				}
			}
			if limit == 0 && accepts.Load() != clients {
				t.Fatalf("default transport reopened upstreams: %d accepts, want %d", accepts.Load(), clients)
			}
			if limit == 32 && accepts.Load() < clients+32 {
				t.Fatalf("explicit idle limit was not honored: %d accepts", accepts.Load())
			}
		})
	}
}
