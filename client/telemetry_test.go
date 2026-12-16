package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"
)

type traceEvent struct {
	Name     string `json:"event"`
	ID       string `json:"draft_id"`
	Revision int
	Sequence int
	Data     map[string]any
}

func tracedRun(t *testing.T, input, command, expected string, fails bool) []traceEvent {
	t.Helper()
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(dir, "trace")
	unsetEnv(t, "STORY_EVAL_FD")
	t.Setenv("STORY_EVAL_TRACE", path)
	t.Setenv("STORY_EVAL_RUN_ID", "r1")
	t.Setenv("STORY_EVAL_TURN", "0")
	t.Setenv("STORY_EVAL_CALL", "2")
	var output strings.Builder
	err = run(strings.Fields(command), strings.NewReader(input), &output)
	if (err != nil) != fails {
		t.Fatalf("%s: %v", command, err)
	}
	// Only replay stateless raw fixtures, never a workspace mutation.
	if strings.HasPrefix(expected, "preview.") || strings.HasPrefix(expected, "submit.") || strings.HasPrefix(expected, "recover.") {
		if !strings.HasPrefix(command, "draft ") {
			unsetEnv(t, "STORY_EVAL_RUN_ID")
			var plain strings.Builder
			plainErr := run(strings.Fields(command), strings.NewReader(input), &plain)
			if plain.String() != output.String() || fmt.Sprint(plainErr) != fmt.Sprint(err) {
				t.Fatalf("telemetry changed CLI response: %s", command)
			}
		}
	}
	b, err := os.ReadFile(path)
	if err != nil || !strings.HasSuffix(string(b), "\n") || strings.Contains(string(b), "private") || strings.Contains(string(b), "game-secret") {
		t.Fatalf("bad trace: %s %v", b, err)
	}
	lines := strings.Split(strings.TrimSuffix(string(b), "\n"), "\n")
	want := strings.Fields(expected + " cli.finished")
	if len(lines) != len(want) {
		t.Fatalf("%s: %s", command, b)
	}
	rows := make([]traceEvent, len(lines))
	for i, line := range lines {
		row := &rows[i]
		var obj map[string]any
		if json.Unmarshal([]byte(line), row) != nil || json.Unmarshal([]byte(line), &obj) != nil || row.Sequence != i || row.Name != want[i] || obj["schema"] != "aci.event/1" || obj["source"] != "cli" || obj["run_id"] != "r1" || obj["turn_index"] != float64(0) || obj["call_index"] != float64(2) {
			t.Fatalf("%s: %s", command, b)
		}
		if i == len(lines)-1 {
			if len(obj) != 8 || fails && (row.Data["outcome"] != "error" || row.Data["error_code"] == nil) || !fails && row.Data["outcome"] != "ok" {
				t.Fatal(line)
			}
		} else if row.Data["path"] == "raw" {
			if len(obj) != 8 {
				t.Fatal(line)
			}
		} else if row.ID == "" || row.Revision < 1 {
			t.Fatal(line)
		}
	}
	return rows
}

func TestTelemetryDraft(t *testing.T) {
	var commits atomic.Int32
	var request atomic.Value
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case root + "/a/branches/main/context":
			g := guideFixture("context", "onboarding.preview", "read_only", "preview")
			json.NewEncoder(w).Encode(map[string]any{"save": "a", "branch": "main", "version": version, "step": 0, "node": 0, "cursor": "c", "mode": "full", "guide": g, "material": json.RawMessage(strings.Replace(kitchenMaterial, `["brew"]`, `["brew","other"]`, 1))})
		case root + "/a/branches/main/query":
			g := guideFixture("preview", "simulation.review", "review", "commit")
			json.NewEncoder(w).Encode(map[string]any{"guide": g, "data": map[string]any{"valid": true, "version": version, "outcomes": []any{}}})
		case root + "/a/branches/main/turns":
			var q commitRequest
			json.NewDecoder(r.Body).Decode(&q)
			request.Store(q.RequestID)
			commits.Add(1)
			w.WriteHeader(502)
		case root + "/a/branches/main/turns/verify":
			io.WriteString(w, `{"save":"a","branch":"main","version":"0123456789abcdef","node":1,"step":1,"rendered":"private"}`)
		default:
			t.Error(r.URL.Path)
		}
	})
	t.Setenv("STORY_SAVE", "a")
	step := func(input, cmd, want string) traceEvent {
		t.Helper()
		return tracedRun(t, input, "draft "+cmd, want, false)[0]
	}
	tracedRun(t, "", "", "", false)
	step("private", "new --stdin", "draft.created")
	if e := tracedRun(t, "", "draft preview", "", true)[0]; e.Data["error_code"] != "MISSING_MINUTES" {
		t.Fatal(e)
	}
	tracedRun(t, "", "draft action give --item private --to private", "", true)
	add := func() string {
		return step("", "action prepare --device brewer --ingredient grounds --recipe brew", "action.added").Data["action_id"].(string)
	}
	id := add()
	update := step(`{"recipe":"other"}`, "patch --action "+id+" --stdin", "action.updated")
	if update.Revision != 3 || update.Data["action_id"] != id || update.Data["operation"] != "prepare" {
		t.Fatal(update)
	}
	step(`{"recipe":"other"}`, "action patch "+id+" --stdin", "")
	if e := step("", "action remove "+id, "action.removed"); e.Data["action_count"] != float64(0) {
		t.Fatal(e)
	}
	id = add()
	if e := step("", "discard", "draft.discarded"); e.ID != "d1" || e.Revision != 6 || !reflect.DeepEqual(e.Data["action_ids"], []any{id}) {
		t.Fatal(e)
	}
	step("private", "new --stdin", "draft.created")
	if e := step(`{"minutes":0,"narration":"private"}`, "patch --stdin", "draft.edited"); e.Data["field"] != "patch" {
		t.Fatal(e)
	}
	for i := 0; i < 2; i++ {
		e := step("", "preview", "preview.completed")
		if e.ID != "d2" || e.Revision != 8 || e.Data["status"] != "reviewed" || !reflect.DeepEqual(e.Data["action_ids"], []any{}) {
			t.Fatal(e)
		}
	}
	rows := tracedRun(t, "", "draft submit --revision 8", "submit.started submit.unknown", true)
	ref := fmt.Sprintf("%x", sha256.Sum256([]byte("r1\x00"+request.Load().(string))))
	if rows[0].Data["request_ref"] != ref || rows[1].Data["request_ref"] != ref {
		t.Fatal(rows)
	}
	for _, status := range []string{"verified", "cached"} {
		e := step("", "recover", "recover.completed")
		if e.Data["status"] != status || e.Data["request_ref"] != ref || commits.Load() != 1 {
			t.Fatal(e)
		}
	}
}

func TestTelemetryRaw(t *testing.T) {
	const input = `{"protocol":"building/1","ticket":"private","draft":{"actions":[{"id":"private","type":"inventory.Give"},{"type":"building.Prepare"},{"type":"inventory.Give"}]}}`
	const receipt = `{"save":"a","branch":"main","version":"0123456789abcdef","node":1,"step":1,"rendered":"private","text":"private"}`
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/query") {
			data := map[string]any{"version": version, "valid": true, "outcomes": []any{}}
			if r.Header.Get("Story-Guide") == "1" {
				json.NewEncoder(w).Encode(map[string]any{"guide": guideFixture("preview", "simulation.review", "review", "commit"), "data": data})
			} else {
				b, _ := json.Marshal(data)
				json.NewEncoder(w).Encode(map[string]any{"text": string(b)})
			}
			return
		}
		var req commitRequest
		json.NewDecoder(r.Body).Decode(&req)
		switch req.RequestID {
		case "reject":
			w.WriteHeader(409)
			io.WriteString(w, `{"written":false}`)
		case "wrong":
			io.WriteString(w, strings.Replace(receipt, "main", "other", 1))
		default:
			w.Header().Set("Idempotency-Replayed", "true")
			io.WriteString(w, receipt)
		}
	})
	t.Setenv("STORY_SAVE", "a")
	t.Setenv("STORY_BRANCH", "main")
	for _, tc := range []struct {
		cmd, want string
		fails     bool
	}{
		{"graph preview --brief", "preview.completed", false},
		{"--guide graph preview --brief", "preview.completed", false},
		{"--request-id private commit " + version, "submit.started submit.confirmed", false},
		{"--guide --request-id private commit " + version, "submit.started submit.confirmed", false},
		{"--request-id private verify " + version, "recover.completed", false},
		{"--request-id reject commit " + version, "submit.started submit.rejected", true},
		{"--guide --request-id wrong commit " + version, "submit.started submit.unknown", true},
	} {
		rows := tracedRun(t, input, tc.cmd, tc.want, tc.fails)
		for _, e := range rows[:len(rows)-1] {
			if e.Data["path"] != "raw" || !reflect.DeepEqual(e.Data["operations"], []any{"give", "prepare", "give"}) || e.Name == "submit.confirmed" && e.Data["replayed"] != true {
				t.Fatal(e)
			}
		}
	}
}
