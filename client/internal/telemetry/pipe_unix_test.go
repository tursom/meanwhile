//go:build unix

package telemetry

import (
	"io"
	"os"
	"strconv"
	"strings"
	"testing"
	"time"
)

func TestPipe(t *testing.T) {
	for _, mode := range []string{"read", "closed", "full"} {
		t.Run(mode, func(t *testing.T) {
			setup(t, "")
			r, w, err := os.Pipe()
			if err != nil {
				t.Fatal(err)
			}
			defer r.Close()
			defer w.Close()
			t.Setenv("STORY_EVAL_FD", strconv.Itoa(int(w.Fd())))
			tr := Open()
			if tr == nil {
				t.Fatal("disabled")
			}
			if mode == "closed" {
				r.Close()
			}
			done := make(chan bool, 1)
			go func() {
				if mode != "read" {
					data := map[string]any{"action_count": 0}
					for i := 0; tr.write != nil && i < 100000; i++ {
						tr.Emit("draft.created", Draft{"d1", 1}, data)
					}
				}
				dropped := tr.write == nil
				tr.Finish(nil)
				done <- dropped
			}()
			select {
			case dropped := <-done:
				if dropped != (mode != "read") {
					t.Fatal("unexpected drop state")
				}
			case <-time.After(2 * time.Second):
				t.Fatal("blocked pipe")
			}
			w.Close()
			if mode != "closed" {
				b, err := io.ReadAll(r)
				if err != nil || len(b) == 0 || strings.Contains(string(b), "cli.finished") != (mode == "read") {
					t.Fatal("bad fragment", err)
				}
			}
		})
	}
}
