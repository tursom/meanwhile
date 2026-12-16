//go:build (linux && !android) || (darwin && !ios)

package workspace

import (
	"io"
	"os"
	"path/filepath"
	"testing"
)

func TestStorePrivatePermissions(t *testing.T) {
	root := filepath.Join(t.TempDir(), "private")
	s := openTestStore(t, root)
	if err := s.Save(1); err != nil {
		t.Fatal(err)
	}
	lockPath := s.lock.Name()
	for path, want := range map[string]os.FileMode{root: 0700, lockPath: 0600, s.path: 0600} {
		info, err := os.Lstat(path)
		if err != nil {
			t.Fatal(err)
		}
		if got := info.Mode().Perm(); got != want {
			t.Fatalf("%s: mode %o, want %o", path, got, want)
		}
	}
	if err := os.Chmod(s.path, 0644); err != nil {
		t.Fatal(err)
	}
	var dst int
	if _, err := s.Load(&dst); err == nil {
		t.Fatal("read public state")
	}
	if err := s.Save(2); err == nil {
		t.Fatal("replaced public state")
	}
	if err := s.Close(); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(lockPath, 0644); err != nil {
		t.Fatal(err)
	}
	rejectStore(t, root, storeTestKey)
	if err := os.Chmod(lockPath, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(root, 0755); err != nil {
		t.Fatal(err)
	}
	rejectStore(t, root, storeTestKey)
}

func TestStoreReplaceAndLostLock(t *testing.T) {
	root := filepath.Join(t.TempDir(), "private")
	s := openTestStore(t, root)
	if err := s.Save(12345); err != nil {
		t.Fatal(err)
	}
	old, err := os.Open(s.path)
	if err != nil {
		t.Fatal(err)
	}
	defer old.Close()
	if err := s.Save(2); err != nil {
		t.Fatal(err)
	}
	if b, err := io.ReadAll(old); err != nil || string(b) != "12345" {
		t.Fatalf("old file truncated: %q %v", b, err)
	}
	if err := os.Remove(s.lock.Name()); err != nil {
		t.Fatal(err)
	}
	next := openTestStore(t, root)
	if err := s.Save(3); err == nil {
		t.Fatal("wrote after losing lock file")
	}
	var dst int
	if ok, err := next.Load(&dst); !ok || err != nil || dst != 2 {
		t.Fatalf("new holder: %t %v %v", ok, err, dst)
	}
}
