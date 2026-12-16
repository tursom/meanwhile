//go:build (!linux && !darwin && !windows) || android || ios

package workspace

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestStoreUnsupported(t *testing.T) {
	root := filepath.Join(t.TempDir(), "private")
	if s, err := Open(root, strings.Repeat("a", 64)); s != nil || !errors.Is(err, errors.ErrUnsupported) {
		t.Fatalf("unexpected open: %v %v", s, err)
	}
	if _, err := os.Stat(root); !errors.Is(err, os.ErrNotExist) {
		t.Fatalf("touched workspace: %v", err)
	}
}
