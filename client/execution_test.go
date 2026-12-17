package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strings"
	"testing"

	"story/internal/gen"
)

func TestExecution(t *testing.T) {
	for _, tc := range []struct{ cmd, status, input string }{
		{"apply", "committed", `{"expected_rev":9007199254740993,"batch":{"commands":[]}}`},
		{"apply", "suspended", `{"expected_rev":9007199254740993,"batch":{"commands":[]}}`},
		{"query", "needs_search", `{"query":"custom.Read"}`},
		{"query", "needs_overlay", `{"query":"custom.Read"}`},
		{"resume", "done", `{"continuation":"cursor","payload":{"kind":"search","chunks":[]}}`},
		{"resume", "committed", `{"continuation":"cursor","payload":{"kind":"barrier_replies","replies":{}}}`},
	} {
		t.Run(tc.cmd+"-"+tc.status, func(t *testing.T) {
			response := fmt.Sprintf(`{"status":%q,"revision":9007199254740994}`, tc.status)
			serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
				if r.Method != http.MethodPost || r.URL.Path != "/api/v2/workspaces/雨 天/"+tc.cmd || r.Header.Get("Authorization") != "Bearer game-secret" {
					t.Errorf("unexpected request %s %s", r.Method, r.URL.Path)
				}
				var body object
				if json.NewDecoder(r.Body).Decode(&body) != nil || body["token"] != nil {
					t.Error("invalid request")
				}
				if tc.cmd != "resume" && string(body["branch"]) != `"出门"` {
					t.Error("wrong branch")
				}
				if tc.cmd == "apply" && (string(body["expected_rev"]) != "9007199254740993" || !strings.Contains(string(body["batch"]), `"request_id":"input-id"`)) {
					t.Error("lost precision or request id")
				}
				io.WriteString(w, response)
			})
			t.Setenv("STORY_TOKEN", "game-secret")
			args := []string{"--json", "--workspace", "雨 天"}
			if tc.cmd != "resume" {
				args = append(args, "--branch", "出门")
			}
			if tc.cmd == "apply" {
				args = append(args, "--request-id", "input-id")
			}
			invoke(t, tc.input, response, append(args, tc.cmd, "-")...)
		})
	}
}

func TestV2RejectsConflictsBeforeIO(t *testing.T) {
	serveRaw(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected network request") })
	t.Setenv("STORY_TOKEN", "game-secret")
	failure(t, `{}`, "--workspace", "..", "query")
	failure(t, `{}`, "--workspace", "old", "--save", "new", "query")
	failure(t, `{"token":null}`, "--workspace", "id", "apply")
	failure(t, `{"branch":"other"}`, "--workspace", "id", "--branch", "main", "query")
	failure(t, `{"batch":{"request_id":"other"}}`, "--workspace", "id", "--request-id", "id", "apply")
	failure(t, `{}`, "--workspace", "id", "--request-id", "id", "resume")
}

func TestV2Error(t *testing.T) {
	serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(409)
		io.WriteString(w, `{"error":{"code":"VERSION_CONFLICT","detail":"old game-secret","written":false,"span":{"pack_id":"example","rule":"Read","line":3,"col":4},"context":{}}}`)
	})
	t.Setenv("STORY_TOKEN", "game-secret")
	msg := failure(t, `{}`, "--save", "id", "query")
	guideContains(t, msg, "VERSION_CONFLICT", "written=false", "old [redacted]", "3:4")
	if strings.Contains(msg, "game-secret") {
		t.Fatal("secret in error")
	}
}

func TestGeneratedCatalog(t *testing.T) {
	if !gen.StoryQuery("scene") || gen.StoryQuery("commit") || !gen.CommitConstraint("interaction.transfer") || gen.CommitConstraint("unknown.block") {
		t.Error("unsafe command or constraint")
	}
	for cmd, name := range map[string]string{"query": "std.time_stepped.Clock", "apply": "std.time_stepped.Advance"} {
		guideContains(t, guideRun(t, "", cmd, "--help"), name, "ref(node)")
	}
}
