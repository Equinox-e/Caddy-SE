package l4subroute

import (
	"context"
	"encoding/json"
	"fmt"
	"testing"

	"github.com/caddyserver/caddy/v2"
	"github.com/mholt/caddy-l4/layer4"
	_ "github.com/mholt/caddy-l4/modules/l4proxy"
)

func TestNestedProxyPropagatesUnreadTCPRequirement(t *testing.T) {
	for _, fd := range []bool{false, true} {
		t.Run(fmt.Sprintf("fd=%v", fd), func(t *testing.T) {
			ctx, cancel := caddy.NewContext(caddy.Context{Context: context.Background()})
			defer cancel()
			extra := ""
			if fd {
				extra = `,"fd_handoff_socket":"/tmp/test-unread-handoff"`
			}
			var routes layer4.RouteList
			config := fmt.Sprintf(`[{"handle":[{"handler":"subroute","routes":[{"handle":[{"handler":"proxy","upstreams":[{"dial":["127.0.0.1:12345"]}]%s}]}]}]}]`, extra)
			if err := json.Unmarshal([]byte(config), &routes); err != nil {
				t.Fatal(err)
			}
			if err := routes.Provision(ctx); err != nil {
				t.Fatal(err)
			}
			if got := routes.NeedsUnreadTCP(); got != fd {
				t.Fatalf("outer route requirement=%v, want%v", got, fd)
			}
		})
	}
}
