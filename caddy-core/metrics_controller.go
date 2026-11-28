//go:build native_http_controller

package caddy

import "net/http"

// The compact controller does not register any metrics endpoint or app.
type contextMetrics struct{}

func (*Context) initMetrics() {}

func instrumentAdminHandler(_, _ string, next http.Handler) http.Handler {
	return next
}

func recordAdminError(_, _, _ string) {}

func recordConfigResult(_ bool) {}
