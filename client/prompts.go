package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
)

// Only this explicit developer command runs Python. Resolve the helper beside
// the installed workspace binary, never relative to an arbitrary current directory.
func runPrompts(args []string, out io.Writer) error {
	exe, err := os.Executable()
	if err != nil {
		return err
	}
	tool := filepath.Join(filepath.Dir(filepath.Dir(exe)), "tools", "story_prompts.py")
	if info, err := os.Stat(tool); err != nil || !info.Mode().IsRegular() {
		return errors.New("prompts 仅支持源码工作区，请在项目根目录使用 python3 -m tools.story_prompts")
	}
	python := "python3"
	if runtime.GOOS == "windows" {
		python = "python"
	}
	cmd := exec.Command(python, append([]string{"-E", "-s", "-B", "-X", "utf8", "-m", "tools.story_prompts"}, args...)...)
	cmd.Dir = filepath.Dir(filepath.Dir(tool))
	cmd.Stdout = out
	cmd.Stderr = os.Stderr
	cmd.Env = []string{"PATH=" + os.Getenv("PATH")}
	if err := cmd.Run(); err != nil {
		return fmt.Errorf("提示词检查失败: %w", err)
	}
	return nil
}
