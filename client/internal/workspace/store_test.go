//go:build (linux && !android) || (darwin && !ios) || windows

package workspace

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const storeTestKey = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"

func openTestStore(t *testing.T, root string) *Store {
	t.Helper()
	s, err := Open(root, storeTestKey)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if err := s.Close(); err != nil {
			t.Error(err)
		}
	})
	return s
}

func rejectStore(t *testing.T, root, key string) {
	t.Helper()
	if s, err := Open(root, key); err == nil {
		s.Close()
		t.Fatalf("unexpectedly opened %q with key %q", root, key)
	}
}

func TestStoreInputs(t *testing.T) {
	root := filepath.Join(t.TempDir(), "new")
	for _, key := range []string{"", storeTestKey[1:], storeTestKey + "a", strings.ToUpper(storeTestKey), "g" + storeTestKey[1:], "../" + storeTestKey[3:]} {
		rejectStore(t, root, key)
	}
	if _, err := os.Stat(root); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("bad key touched root: %v", err)
	}
	rejectStore(t, "", storeTestKey)
	rejectStore(t, ".", storeTestKey)
}

func TestStoreRoundTrip(t *testing.T) {
	root := filepath.Join(t.TempDir(), "nested", "private")
	s := openTestStore(t, root)
	var dst map[string]int
	if ok, err := s.Load(&dst); ok || err != nil {
		t.Fatalf("missing: %t %v", ok, err)
	}
	if err := s.Save(map[string]int{"x": 42}); err != nil {
		t.Fatal(err)
	}
	rejectStore(t, root, storeTestKey)
	other, err := Open(root, strings.Repeat("a", 64))
	if err != nil {
		t.Fatal(err)
	}
	defer other.Close()
	if ok, err := other.Load(&dst); ok || err != nil {
		t.Fatalf("other key: %t %v", ok, err)
	}
	if err := s.Close(); err != nil {
		t.Fatal(err)
	}
	if _, err := s.Load(&dst); !errors.Is(err, os.ErrClosed) {
		t.Fatalf("closed load: %v", err)
	}
	if err := s.Save(nil); !errors.Is(err, os.ErrClosed) {
		t.Fatalf("closed save: %v", err)
	}
	s = openTestStore(t, root)
	if ok, err := s.Load(&dst); !ok || err != nil || dst["x"] != 42 {
		t.Fatalf("reopen: %t %v %v", ok, err, dst)
	}
	if err := s.Save(struct{}{}); err != nil {
		t.Fatal(err)
	}
	dst = nil
	if ok, err := s.Load(&dst); !ok || err != nil || dst == nil || len(dst) != 0 {
		t.Fatalf("empty replacement: %t %v %v", ok, err, dst)
	}
}

func TestStoreInvalidJSON(t *testing.T) {
	s := openTestStore(t, filepath.Join(t.TempDir(), "private"))
	for _, broken := range []string{"", "{", "{} {}"} {
		if err := os.WriteFile(s.path, []byte(broken), 0600); err != nil {
			t.Fatal(err)
		}
		var dst any
		if ok, err := s.Load(&dst); ok || err == nil {
			t.Fatalf("accepted %q: %t %v", broken, ok, err)
		}
	}
}

func TestStoreFailurePreservesState(t *testing.T) {
	root := filepath.Join(t.TempDir(), "private")
	s := openTestStore(t, root)
	if err := s.Save(42); err != nil {
		t.Fatal(err)
	}
	if err := s.Save(make(chan int)); err == nil {
		t.Fatal("marshal failure lost")
	}
	// A second name on the original file must block both reads and replacement.
	alias := filepath.Join(root, "alias")
	if err := os.Link(s.path, alias); err != nil {
		t.Fatal(err)
	}
	var dst int
	if _, err := s.Load(&dst); err == nil {
		t.Fatal("read shared file")
	}
	if err := s.Save(99); err == nil {
		t.Fatal("overwrote shared file")
	}
	if err := os.Remove(alias); err != nil {
		t.Fatal(err)
	}
	if ok, err := s.Load(&dst); !ok || err != nil || dst != 42 {
		t.Fatalf("original lost: %t %v %v", ok, err, dst)
	}
	if entries, err := os.ReadDir(root); err != nil || len(entries) != 2 {
		t.Fatalf("expected only JSON and lock: %v %v", entries, err)
	}
}

func TestStoreRejectLinks(t *testing.T) {
	base := t.TempDir()
	root := filepath.Join(base, "private")
	link := filepath.Join(base, "link")
	s := openTestStore(t, root)
	if err := os.Symlink(root, link); err != nil {
		t.Skipf("symlinks unavailable: %v", err)
	}
	rejectStore(t, link, strings.Repeat("b", 64))
	rejectStore(t, filepath.Join(link, "child"), storeTestKey)
	target := filepath.Join(root, "target")
	if err := os.WriteFile(target, []byte("42"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Symlink(target, s.path); err != nil {
		t.Fatal(err)
	}
	var dst int
	if _, err := s.Load(&dst); err == nil {
		t.Fatal("followed state link")
	}
	if err := s.Save(99); err == nil {
		t.Fatal("accepted state link")
	}
	if b, err := os.ReadFile(target); err != nil || string(b) != "42" {
		t.Fatalf("link target changed: %q %v", b, err)
	}
	key := strings.Repeat("c", 64)
	if err := os.Symlink(target, filepath.Join(root, key+".lock")); err != nil {
		t.Fatal(err)
	}
	rejectStore(t, root, key)
}
