//go:build (linux && !android) || (darwin && !ios) || windows

package workspace

import (
	"bufio"
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

func TestStoreProcessLock(t *testing.T) {
	const childRoot = "STORY_WORKSPACE_LOCK_TEST_ROOT"
	if root := os.Getenv(childRoot); root != "" {
		s := openTestStore(t, root)
		if err := s.Save("saved"); err != nil {
			t.Fatal(err)
		}
		fmt.Println("locked")
		io.Copy(io.Discard, os.Stdin) // wait for kill, or EOF if parent exits
		return
	}

	root := filepath.Join(t.TempDir(), "private")
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, os.Args[0], "-test.run=^TestStoreProcessLock$")
	cmd.Env = append(os.Environ(), childRoot+"="+root)
	cmd.Stderr = os.Stderr
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	defer stdin.Close()
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		if cmd.ProcessState == nil {
			cmd.Process.Kill()
			cmd.Wait()
		}
	}()
	line, err := bufio.NewReader(stdout).ReadString('\n')
	if err != nil || line != "locked\n" {
		t.Fatalf("child failed to acquire lock: %q %v", line, err)
	}
	rejectStore(t, root, storeTestKey)
	if err := cmd.Process.Kill(); err != nil {
		t.Fatal(err)
	}
	if err := cmd.Wait(); err == nil || ctx.Err() != nil {
		t.Fatalf("expected killed child, got %v (context: %v)", err, ctx.Err())
	}
	s := openTestStore(t, root)
	var dst string
	if ok, err := s.Load(&dst); err != nil || !ok || dst != "saved" {
		t.Fatalf("after kill: %t %v %q", ok, err, dst)
	}
	if err := s.Save("recovered"); err != nil {
		t.Fatal(err)
	}
}
