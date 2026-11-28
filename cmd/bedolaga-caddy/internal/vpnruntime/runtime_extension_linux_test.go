//go:build linux && !native_http_research

package vpnruntime

import "testing"

func TestDefaultBuildDoesNotInstallNativeHTTPResearch(t *testing.T) {
	if prepareRuntimeExtension != nil {
		t.Fatal("research HTTP selection activated in the default build")
	}
}
