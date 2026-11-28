//go:build bedolaga_markdown_worker && !linux

package templates

import "os/exec"

func markdownProcessAttributes(cmd *exec.Cmd) {}
