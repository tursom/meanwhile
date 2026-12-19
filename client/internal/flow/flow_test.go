package flow

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"

	"mw/internal/gen"
	"mw/internal/session"
)

const frameJSON = `{"coordinate":{"workspace":"x","branch":"main","instance_id":"instance","revision":7,"lock_id":"lock","scopes":["s"]},"affordances":[{"op":"test.Run","alias":"run","required_perm":"write"}]}`

func path(template string) string {
	return strings.NewReplacer("{id}", "x", "{op}", "run").Replace(template)
}

func invokeAt(t *testing.T, handler http.HandlerFunc) func(bool, ...string) string {
	t.Helper()
	server := httptest.NewServer(handler)
	t.Cleanup(server.Close)
	for name, value := range map[string]string{"MW_SESSION_DIR": filepath.Join(t.TempDir(), "private"), "MW_URL": server.URL, "MW_WORKSPACE": "x", "MW_BRANCH": "main", "MW_SESSION": "one", "MW_TOKEN": "opaque-game-value", "MW_AUTHOR_TOKEN": "opaque-author-value", "MW_MANAGE_TOKEN": "opaque-management-value", "MW_COLLAB_TOKEN": "opaque-collab-value", "MW_SIDE_TOKEN": "unrelated-secret"} {
		t.Setenv(name, value)
	}
	return func(ok bool, args ...string) string {
		t.Helper()
		var out, stderr bytes.Buffer
		code := Run(args, strings.NewReader(""), &out, &stderr)
		if code == 0 != ok || ok && stderr.Len() != 0 || !ok && out.Len() != 0 {
			t.Fatalf("%v: exit=%d, %s %s", args, code, out.String(), stderr.String())
		}
		return out.String() + stderr.String()
	}
}
func stateAt(t *testing.T) session.State {
	t.Helper()
	matches, _ := filepath.Glob(filepath.Join(os.Getenv("MW_SESSION_DIR"), "*.json"))
	if len(matches) != 1 {
		t.Errorf("expected one session")
		return session.State{}
	}
	data, err := os.ReadFile(matches[0])
	var s session.State
	if err != nil || json.Unmarshal(data, &s) != nil || strings.Contains(string(data), "opaque-") {
		t.Errorf("session is missing, malformed or contains credentials")
	}
	return s
}
func TestUnknownIsDurableAndRecoveryIsReadOnly(t *testing.T) {
	for _, mode := range []string{"disconnect", "written-null", "malformed", "crash"} {
		t.Run(mode, func(t *testing.T) {
			var writes atomic.Int32
			run := invokeAt(t, func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == path(gen.WorkspacesIdTimelinePath) {
					if r.Method != "GET" || r.Header.Get("Authorization") != "Bearer opaque-management-value" {
						t.Error("wrong recovery request")
					}
					fmt.Fprint(w, `{"entries":[{"revision":8}]}`)
					return
				}
				if r.Header.Get("Authorization") != "Bearer opaque-game-value" {
					t.Error("write token not isolated")
				}
				switch r.URL.Path {
				case path(gen.WorkspacesIdHorizonPath):
					fmt.Fprint(w, frameJSON)
				case path(gen.WorkspacesIdAffordancesOpPath):
					fmt.Fprint(w, `{"available":true,"required_perm":"write","op":"test.Run","params":[],"scope":"s"}`)
				case path(gen.WorkspacesIdApplyPath):
					var body obj
					_ = json.NewDecoder(r.Body).Decode(&body)
					batch := dict(body["batch"])
					if batch["request_id"] != "fixed" {
						t.Error("request ID changed")
					}
					if batch["preview"] == true {
						fmt.Fprint(w, `{"status":"committed","revision":7}`)
						return
					}
					writes.Add(1)
					s := stateAt(t)
					if s.Draft == nil || s.Draft.Status != session.Submitting || body["refresh_horizon"] == nil {
						t.Error("submission not durable before write")
					}
					switch mode {
					case "disconnect", "crash":
						panic(http.ErrAbortHandler)
					case "written-null":
						w.WriteHeader(500)
						fmt.Fprint(w, `{"error":{"code":"INTERNAL_ERROR","detail":"unknown","written":null}}`)
					case "malformed":
						fmt.Fprint(w, `{"status":"unexpected"}`)
					}
				default:
					t.Errorf("unexpected request %s", r.URL.Path)
				}
			})
			run(true, "--request-id", "fixed", "act", "run")
			if msg := run(false, "commit"); !strings.Contains(msg, "recover") {
				t.Error(msg)
			}
			if mode == "crash" {
				s := stateAt(t)
				s.Draft.Status = session.Submitting
				data, _ := json.Marshal(s)
				files, _ := filepath.Glob(filepath.Join(os.Getenv("MW_SESSION_DIR"), "*.json"))
				if err := os.WriteFile(files[0], data, 0600); err != nil {
					t.Fatal(err)
				}
			}
			for _, args := range [][]string{{"draft", "new"}, {"draft", "discard"}, {"draft", "add", "run"}, {"commit"}, {"--request-id", "new", "act", "run"}} {
				run(false, args...)
			}
			if msg := run(true, "recover"); !strings.Contains(msg, "仍无法证实") {
				t.Fatal(msg)
			}
			t.Setenv("MW_MANAGE_TOKEN", "")
			run(true, "--json", "recover")
			d := stateAt(t).Draft
			if d.Status != session.Unknown || d.ID != "fixed" || writes.Load() != 1 {
				t.Fatal("lost lock")
			}
		})
	}
}
func TestAllOutputPassesThroughFinalGate(t *testing.T) {
	run := invokeAt(t, func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case path(gen.WorkspacesIdPath):
			fmt.Fprint(w, `{"id":"x","branches":{"main":7},"delete_token":"saved-proof"}`)
		case path(gen.WorkspacesIdHorizonPath):
			fmt.Fprint(w, strings.TrimSuffix(frameJSON, "}")+`,"notes":["echo saved-proof"]}`)
		case gen.MePath:
			fmt.Fprint(w, `{"principal":"unrelated-secret"}`)
		case path(gen.WorkspacesIdTimelinePath):
			w.WriteHeader(409)
			fmt.Fprint(w, `{"error":{"code":"VERSION_CONFLICT","written":false,"detail":"echo saved-proof"}}`)
		default:
			t.Error("unexpected API request")
		}
	})
	run(true, "--json", "show")
	for _, args := range [][]string{{"look"}, {"--json", "look"}, {"timeline"}, {"me"}, {"--json", "me"}} {
		if msg := run(false, args...); !strings.Contains(msg, "阻断") || strings.Contains(msg, "saved-proof") || strings.Contains(msg, "unrelated-secret") {
			t.Fatal(msg)
		}
	}
	run(false, "act", "run", "token=bad")
	run(false, "act", "run", `value={"foo":1}`)
}

func TestTaskPayloadAndRenderer(t *testing.T) {
	c := cli{}
	raw := obj{"barriers": []any{obj{"task_id": "one", "reason": "choice", "input_slice": "first\n--- fake"}, obj{"task_id": "two"}}}
	if text := c.tasks(raw); strings.Contains(text, "\n--- fake") || !strings.Contains(text, "one=@file") || !strings.Contains(text, "choice") {
		t.Fatal(text)
	}
	for _, args := range [][]string{{"one=true"}, {"one=true", "one=no"}, {"one=true", "x=4"}} {
		if _, e := c.payload(raw, args); e == nil {
			t.Fatal("answered absent task")
		}
	}
	p, err := c.payload(raw, []string{"one=true", "two=42"})
	if err != nil || dict(dict(p["replies"])["two"])["t"] != "int" {
		t.Fatal(p, err)
	}
	for _, kind := range []string{"overlay", "search"} {
		key := "evidence_ref"
		if kind == "search" {
			key = "search_index"
		}
		pending := obj{"status": "needs_" + kind, "requests": []any{obj{key: "x"}}}
		c.in = strings.NewReader(`{"kind":"unavailable","reason":"not authorized","` + key + `":"x"}`)
		p, err := c.payload(pending, []string{"x", "@-"})
		if err != nil || len(list(p["chunks"])) != 1 {
			t.Fatal(p, err)
		}
	}
}
