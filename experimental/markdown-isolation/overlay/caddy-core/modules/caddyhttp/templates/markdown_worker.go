//go:build bedolaga_markdown_worker

package templates

import (
	"bytes"
	"context"
	"fmt"
	"github.com/caddyserver/caddy/v2"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"time"
)

// Experimental: bound process fanout and execution time. Not enabled by default.
var markdownSlots = make(chan struct{}, 2)

func (c TemplateContext) funcMarkdown(input any) (string, error) {
	ctx := context.Background()
	if c.Req != nil {
		ctx = c.Req.Context()
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	select {
	case markdownSlots <- struct{}{}:
		defer func() { <-markdownSlots }()
	case <-ctx.Done():
		return "", ctx.Err()
	}
	exe, err := os.Executable()
	if err != nil {
		return "", err
	}
	cmd := exec.CommandContext(ctx, filepath.Join(filepath.Dir(exe), "caddy-markdown"))
	cmd.Stdin = bytes.NewBufferString(caddy.ToString(input))
	var output bytes.Buffer
	cmd.Stdout = &output
	// Keep the Linux creating thread alive until the child is reaped.
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	markdownProcessAttributes(cmd)
	if err = cmd.Run(); err != nil {
		return "", fmt.Errorf("isolated markdown renderer: %w", err)
	}
	return output.String(), nil
}
