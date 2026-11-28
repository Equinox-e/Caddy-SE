//go:build bedolaga_markdown_worker && linux

package templates

import (
	"os/exec"
	"syscall"
)

func markdownProcessAttributes(cmd *exec.Cmd) {
	cmd.SysProcAttr = &syscall.SysProcAttr{Pdeathsig: syscall.SIGKILL}
}
