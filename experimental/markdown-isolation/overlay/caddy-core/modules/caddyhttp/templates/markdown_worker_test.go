//go:build bedolaga_markdown_worker

package templates

import (
	"context"
	"net/http"
	"testing"
	"time"
)

func TestIsolatedMarkdownCancelled(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	req, _ := http.NewRequestWithContext(ctx, "GET", "http://local/", nil)
	_, err := (TemplateContext{Req: req}).funcMarkdown("# title")
	if err == nil {
		t.Fatal("cancelled rendering unexpectedly succeeded")
	}
}
func TestIsolatedMarkdownSlotCancellation(t *testing.T) {
	markdownSlots <- struct{}{}
	markdownSlots <- struct{}{}
	defer func() { <-markdownSlots; <-markdownSlots }()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	req, _ := http.NewRequestWithContext(ctx, "GET", "http://local/", nil)
	_, err := (TemplateContext{Req: req}).funcMarkdown("# title")
	if err == nil {
		t.Fatal("slot wait ignored cancellation")
	}
}
