// Package telemetry writes one optional aci.event/1 fragment per CLI invocation.
// The caller owns the invocation and emits events serially.
package telemetry

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"strconv"

	"mw/internal/gen"
)

type Trace struct {
	// Check receives a complete encoded event before it leaves the process.
	Check                func([]byte) error
	run                  string
	turn, call, sequence int
	write                func([]byte) (int, error)
	file                 *os.File
	code                 string
}

type Draft struct {
	ID       string `json:"draft_id,omitempty"`
	Revision uint64 `json:"revision,omitempty"`
}

type event struct {
	Schema   string `json:"schema"`
	Run      string `json:"run_id"`
	Turn     int    `json:"turn_index"`
	Call     int    `json:"call_index"`
	Sequence int    `json:"sequence"`
	Source   string `json:"source"`
	Name     string `json:"event"`
	Draft
	Data map[string]any `json:"data"`
}

func validRun(s string) bool {
	if len(s) == 0 || len(s) > 64 {
		return false
	}
	for _, c := range s {
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '_' || c == '-') {
			return false
		}
	}
	return true
}

func index(s string) (int, bool) {
	n, err := strconv.ParseUint(s, 10, strconv.IntSize-1)
	return int(n), err == nil
}

// Open returns nil for disabled or incomplete configuration. No global state:
// even nested calls have independent sequence numbers and failure handling.
func Open() *Trace {
	run := os.Getenv("MW_EVAL_RUN_ID")
	if !validRun(run) {
		return nil
	}
	turn, okTurn := index(os.Getenv("MW_EVAL_TURN"))
	call, okCall := index(os.Getenv("MW_EVAL_CALL"))
	fd, hasFD := os.LookupEnv("MW_EVAL_FD")
	path, hasPath := os.LookupEnv("MW_EVAL_TRACE")
	if !okTurn || !okCall || hasFD == hasPath {
		return nil
	}
	t := &Trace{run: run, turn: turn, call: call}
	if hasFD {
		n, ok := index(fd)
		if !ok || n < 3 || n > 1<<31-1 || !t.pipe(n) {
			return nil
		}
	} else {
		if !filepath.IsAbs(path) || filepath.Clean(path) != path {
			return nil
		}
		// The runner owns the private directory tree. Reject symlinked
		// parents too; O_EXCL rejects existing leaves, including links.
		for dir := filepath.Dir(path); ; dir = filepath.Dir(dir) {
			info, err := os.Lstat(dir)
			if err != nil || !info.IsDir() || info.Mode()&os.ModeSymlink != 0 {
				return nil
			}
			if filepath.Dir(dir) == dir {
				break
			}
		}
		f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
		if err != nil {
			return nil
		}
		t.file, t.write = f, f.Write
	}
	return t
}

func (t *Trace) RequestRef(id string) string {
	sum := sha256.Sum256([]byte(t.run + "\x00" + id))
	return hex.EncodeToString(sum[:])
}

// Emit stops permanently on the first loss. In particular, never append a
// plausible cli.finished to a partial fragment or retry a blocked pipe.
func (t *Trace) Emit(name string, draft Draft, data map[string]any) {
	if t == nil || t.write == nil {
		return
	}
	b, err := json.Marshal(event{gen.TelemetryProtocol, t.run, t.turn, t.call, t.sequence, "cli", name, draft, data})
	if err != nil || len(b) >= 64<<10 || (t.Check != nil && t.Check(b) != nil) {
		t.write = nil
		return
	}
	b = append(b, '\n')
	if n, err := t.write(b); err != nil || n != len(b) {
		t.write = nil
		return
	}
	t.sequence++
}

// ErrorCode accepts local diagnostic codes only, never error text or server data.
func (t *Trace) ErrorCode(code string) {
	if t != nil {
		t.code = code
	}
}

func (t *Trace) Finish(err error) {
	if t == nil {
		return
	}
	data := map[string]any{"outcome": "ok"}
	if err != nil {
		if t.code == "" {
			t.code = "CLI_ERROR"
		}
		data["outcome"], data["error_code"] = "error", t.code
	}
	t.Emit("cli.finished", Draft{}, data)
	t.write = nil
	if t.file != nil {
		_ = t.file.Close()
		t.file = nil
	}
}
