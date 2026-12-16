package telemetry

import (
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func setup(t *testing.T, endpoint string) {
	t.Helper()
	t.Setenv("STORY_EVAL_RUN_ID", "run_1-2")
	t.Setenv("STORY_EVAL_TURN", "0")
	t.Setenv("STORY_EVAL_CALL", "9")
	for _, name := range []string{"STORY_EVAL_FD", "STORY_EVAL_TRACE"} {
		t.Setenv(name, "")
		if err := os.Unsetenv(name); err != nil {
			t.Fatal(err)
		}
	}
	if endpoint != "" {
		t.Setenv("STORY_EVAL_TRACE", endpoint)
	}
}

func TestDisabled(t *testing.T) {
	t.Setenv("STORY_EVAL_RUN_ID", "")
	if Open() != nil {
		t.Fatal("enabled without a run ID")
	}
	// Windows allocates when reading the environment. Disabled tracing must
	// add nothing beyond the single lookup needed to detect it.
	lookup := testing.AllocsPerRun(1000, func() { os.Getenv("STORY_EVAL_RUN_ID") })
	if n := testing.AllocsPerRun(1000, func() {
		tr := Open()
		tr.ErrorCode("INVALID_TEXT")
		tr.Finish(nil)
	}); n > lookup {
		t.Fatalf("disabled allocations = %v, environment lookup = %v", n, lookup)
	}
}

func TestBadConfig(t *testing.T) {
	for _, tc := range []struct{ key, value string }{
		{"TURN", "-1"}, {"TURN", "+1"}, {"CALL", ""}, {"CALL", "1.1"}, {"RUN_ID", "bad.id"},
		{"RUN_ID", strings.Repeat("x", 65)}, {"FD", "3"}, {"FD", ""}, {"TRACE", "relative"},
	} {
		t.Run(tc.key+tc.value, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "trace")
			setup(t, path)
			t.Setenv("STORY_EVAL_"+tc.key, tc.value)
			if tr := Open(); tr != nil {
				tr.Finish(nil)
				t.Fatal("accepted malformed config")
			}
			if _, err := os.Stat(path); !os.IsNotExist(err) {
				t.Fatal("created a trace")
			}
		})
	}
}

func TestExclusiveTrace(t *testing.T) {
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "trace")
	setup(t, path)
	tr := Open()
	if tr == nil {
		t.Fatal("disabled")
	}
	tr.Finish(errors.New("private"))
	tr.Finish(nil)
	if Open() != nil {
		t.Fatal("overwrote trace")
	}
	b, err := os.ReadFile(path)
	if err != nil || strings.Contains(string(b), "private") || strings.Count(string(b), "\n") != 1 || !strings.Contains(string(b), `"error_code":"CLI_ERROR"`) {
		t.Fatal(string(b), err)
	}
	link := filepath.Join(dir, "link")
	if err := os.Symlink(dir, link); err != nil {
		t.Skip(err)
	}
	for _, path := range []string{link, filepath.Join(link, "new")} {
		t.Setenv("STORY_EVAL_TRACE", path)
		if Open() != nil {
			t.Fatal("followed symlink")
		}
	}
}

func TestShortWriteIsTerminal(t *testing.T) {
	n := 0
	tr := &Trace{write: func(b []byte) (int, error) { n++; return len(b) - 1, nil }}
	tr.Emit("draft.created", Draft{"d1", 1}, map[string]any{"action_count": 0})
	tr.Finish(nil)
	if n != 1 {
		t.Fatal("retried after partial write")
	}
}
