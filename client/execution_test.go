package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"testing"

	"story/internal/gen"
)

func workspaceRun(t *testing.T, wantError bool, input string, args ...string) string {
	t.Helper()
	var out strings.Builder
	err := runCLI(args, strings.NewReader(input), &out)
	if (err != nil) != wantError || err != nil && out.Len() != 0 {
		t.Fatalf("%v: output=%q err=%v", args, out.String(), err)
	}
	if err != nil {
		return err.Error()
	}
	return out.String()
}

func TestWorkspaceRoutesMatchPublishedContract(t *testing.T) {
	data, err := os.ReadFile("../schema/openapi.json")
	if os.IsNotExist(err) {
		t.Skip("standalone client")
	}
	var spec struct {
		Paths map[string]map[string]json.RawMessage
	}
	if err != nil || json.Unmarshal(data, &spec) != nil {
		t.Fatalf("invalid OpenAPI: %v", err)
	}
	for command, op := range endpoints {
		if spec.Paths[op.path][strings.ToLower(op.method)] == nil {
			t.Errorf("%s not in OpenAPI", command)
		}
	}
}

func TestWorkspaceCredentialIsolation(t *testing.T) {
	for _, tc := range []struct{ command, token, path string }{
		{"list", manageToken, gen.WorkspacesPath},
		{"author-preview", authorToken, gen.WorkspacesIdStoryAuthorPreviewPath},
		{"review", collabToken, gen.WorkspacesIdCollabReviewsPath},
	} {
		t.Run(tc.command, func(t *testing.T) {
			calls := 0
			serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
				calls++
				if r.Header.Get("Authorization") != "Bearer "+tc.token || r.URL.Path != strings.Replace(tc.path, "{id}", "demo", 1) {
					t.Error("credential or workspace mismatch")
				}
				w.WriteHeader(403)
			})
			for _, env := range []string{gameToken, manageToken, collabToken, authorToken} {
				t.Setenv(env, env)
			}
			workspaceRun(t, true, "{}", "--workspace", "demo", tc.command)
			if calls != 1 {
				t.Errorf("got %d calls, want one", calls)
			}
		})
	}
}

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
			if got := workspaceRun(t, false, tc.input, append(args, tc.cmd, "-")...); got != response {
				t.Fatalf("unexpected receipt: %s", got)
			}
		})
	}
}

func TestWorkspaceFloatWire(t *testing.T) {
	const params = `{"x":{"t":"float","v":1.2500000000000002},"y":{"t":"float","v":5e-324},"n":{"t":"int","v":9007199254740993}}`
	const receipt = `{"status":"done","data":{"t":"map","v":` + params + `}}`
	serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
		var body object
		if json.NewDecoder(r.Body).Decode(&body) != nil || string(body["params"]) != params {
			t.Errorf("changed numeric parameters: %s", body["params"])
		}
		io.WriteString(w, receipt)
	})
	t.Setenv(gameToken, "game-secret")
	input := `{"query":"demo.Read","params":` + params + `}`
	if got := workspaceRun(t, false, input, "--json", "--workspace", "demo", "query", "-"); got != receipt {
		t.Fatalf("changed numeric receipt: %s", got)
	}
}

func TestV2RejectsConflictsBeforeIO(t *testing.T) {
	serveRaw(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected network request") })
	t.Setenv("STORY_TOKEN", "game-secret")
	t.Setenv(manageToken, "manage-secret")
	for _, input := range []string{
		`{"expected_rev":1,"confirm":true}`,
		`{"expected_rev":1,"confirm":false,"delete_token":"snapshot"}`,
		`{"confirm":true,"delete_token":"snapshot"}`,
		`{"expected_rev":null,"confirm":true,"delete_token":"snapshot"}`,
	} {
		guideContains(t, workspaceRun(t, true, input, "--workspace", "id", "delete"), "delete_token")
	}
	workspaceRun(t, true, `{}`, "--workspace", "..", "query")
	workspaceRun(t, true, `{}`, "--workspace", "old", "--save", "new", "query")
	workspaceRun(t, true, `{"token":null}`, "--workspace", "id", "apply")
	workspaceRun(t, true, `{"branch":"other"}`, "--workspace", "id", "--branch", "main", "query")
	workspaceRun(t, true, `{"batch":{"request_id":"other"}}`, "--workspace", "id", "--request-id", "id", "apply")
	workspaceRun(t, true, `{}`, "--workspace", "id", "--request-id", "id", "resume")
}

func TestV2Error(t *testing.T) {
	serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(409)
		io.WriteString(w, `{"error":{"code":"VERSION_CONFLICT","detail":"old game-secret","written":false,"span":{"pack_id":"example","rule":"Read","line":3,"col":4},"context":{}}}`)
	})
	t.Setenv("STORY_TOKEN", "game-secret")
	msg := workspaceRun(t, true, `{}`, "--save", "id", "query")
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
		guideContains(t, workspaceRun(t, false, "", cmd, "--help"), name, "ref(node)")
	}
}
