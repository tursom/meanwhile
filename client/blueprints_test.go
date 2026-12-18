package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"reflect"
	"strings"
	"testing"

	"story/internal/gen"
)

func TestBlueprintReads(t *testing.T) {
	for _, tc := range []struct {
		cmd, path, branch, input string
		args                     []string
		want                     url.Values
	}{
		{"studio", gen.WorkspacesIdStudioPath, "试用", "", []string{"--at", "0"}, url.Values{"branch": {"试用"}, "at": {"0"}}},
		{"studio", gen.WorkspacesIdStudioPath, "", `{"branch":"test","at":9007199254740993}`, []string{"-"}, url.Values{"branch": {"test"}, "at": {"9007199254740993"}}},
		{"blueprints", gen.WorkspacesIdBlueprintsPath, "side", "", []string{"--at=9"}, url.Values{"branch": {"side"}, "at": {"9"}}},
		{"blueprint-updates", gen.WorkspacesIdBlueprintsUpdatesPath, "", "", nil, url.Values{"branch": {"main"}}},
		{"blueprint-history", gen.WorkspacesIdBlueprintsHistoryPath, "side", "", []string{"--cursor", "a +&=", "--limit", "5"}, url.Values{"branch": {"side"}, "cursor": {"a +&="}, "limit": {"5"}}},
		{"blueprint-history", gen.WorkspacesIdBlueprintsHistoryPath, "", `{"limit":2,"cursor":"next"}`, []string{"-"}, url.Values{"branch": {"main"}, "cursor": {"next"}, "limit": {"2"}}},
	} {
		t.Run(tc.cmd, func(t *testing.T) {
			serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
				if r.Header.Get("Authorization") != "Bearer manage-secret" || r.Method != http.MethodGet ||
					r.URL.Path != strings.Replace(tc.path, "{id}", "旧 城", 1) || !reflect.DeepEqual(r.URL.Query(), tc.want) || r.ContentLength != 0 {
					t.Errorf("unexpected %s %s", r.Method, r.URL)
				}
				io.WriteString(w, `{"ok":true}`)
			})
			t.Setenv("STORY_BRANCH", tc.branch)
			t.Setenv(manageToken, "manage-secret")
			args := append([]string{"--workspace", "旧 城", "--json", tc.cmd}, tc.args...)
			if got := workspaceRun(t, false, tc.input, args...); got != `{"ok":true}` {
				t.Fatalf("unexpected output %q", got)
			}
		})
	}
}

const blueprintDraft = `{"branch":"side","expected_rev":9007199254740993,"request_id":"opaque","source_lock_id":"source","changes":[{"op":"undo_blueprint"}]}`
const resolveBody = `{"draft":` + blueprintDraft + `}`
const previewBody = `{"draft":` + blueprintDraft + `,"selection":"selected-secret"}`
const applyBody = `{"draft":` + blueprintDraft + `,"selection":"selected-secret","approval":"approved-secret","confirm":true}`

func TestBlueprintDraftAndAuthority(t *testing.T) {
	const ready = `{"status":"ready","revision":9007199254740993,"source_lock_id":"source","target_lock_id":"target",
		"approval":"approved-secret","blockers":[],"plan_digest":"plan","result_digest":"result","report_digest":"report"}`
	const receipt = `{"status":"committed","branch":"side","revision":9007199254740998,"request_id":"opaque",
		"source_lock_id":"source","target_lock_id":"target","report_digest":"report","replayed":true}`
	for _, tc := range []struct {
		cmd, path, token, input, response string
		fail                              bool
	}{
		{"blueprint-resolve", gen.WorkspacesIdBlueprintsResolvePath, manageToken, resolveBody, `{"status":"resolved","selection":"selected-secret","target_lock_id":"target","blockers":[]}`, false},
		{"blueprint-resolve", gen.WorkspacesIdBlueprintsResolvePath, manageToken, resolveBody, `{"status":"no_change"}`, false},
		{"blueprint-resolve", gen.WorkspacesIdBlueprintsResolvePath, manageToken, resolveBody, `{"status":"blocked","selection":"unexpected"}`, true},
		{"blueprint-preview", gen.WorkspacesIdBlueprintsPreviewPath, authorToken, previewBody, `{"status":"blocked","blockers":["missing"]}`, false},
		{"blueprint-preview", gen.WorkspacesIdBlueprintsPreviewPath, authorToken, previewBody, ready, false},
		{"blueprint-preview", gen.WorkspacesIdBlueprintsPreviewPath, authorToken, previewBody, strings.Replace(ready, "approved-secret", "", 1), true},
		{"blueprint-preview", gen.WorkspacesIdBlueprintsPreviewPath, authorToken, previewBody, strings.Replace(ready, "[]", `["unsafe"]`, 1), true},
		{"blueprint-apply", gen.WorkspacesIdBlueprintsApplyPath, authorToken, applyBody, receipt, false},
		{"blueprint-apply", gen.WorkspacesIdBlueprintsApplyPath, authorToken, applyBody, strings.Replace(receipt, "side", "other", 1), true},
	} {
		t.Run(tc.cmd, func(t *testing.T) {
			serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
				if r.Header.Get("Authorization") != "Bearer "+tc.token || r.Method != http.MethodPost ||
					r.URL.Path != strings.Replace(tc.path, "{id}", "demo", 1) || r.URL.RawQuery != "" {
					t.Error("unexpected blueprint request")
				}
				var got, want object
				if json.NewDecoder(r.Body).Decode(&got) != nil || json.Unmarshal([]byte(tc.input), &want) != nil || !reflect.DeepEqual(got, want) {
					t.Error("changed signed request")
				}
				io.WriteString(w, tc.response)
			})
			for _, env := range []string{gameToken, manageToken, authorToken, collabToken} {
				t.Setenv(env, env)
			}
			got := workspaceRun(t, tc.fail, tc.input, "--workspace", "demo", "--branch", "side", "--request-id", "opaque", "--json", tc.cmd, "-")
			if !tc.fail && got != tc.response {
				t.Error("changed blueprint receipt")
			}
		})
	}
}

func TestBlueprintRejectsBeforeNetwork(t *testing.T) {
	serveRaw(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected request") })
	t.Setenv(manageToken, "manage-secret")
	workspaceRun(t, true, previewBody, "--workspace", "demo", "blueprint-preview")
	t.Setenv(authorToken, "author-secret")
	if msg := workspaceRun(t, true, "", "--workspace", "demo", "blueprint-apply", applyBody); strings.Contains(msg, "secret") {
		t.Fatal("inline credential echoed in path error")
	}
	for _, args := range [][]string{
		{"studio", "--at", "-1"}, {"studio", "--at", "1", "--at", "2"}, {"blueprint-updates", "--at=1"},
		{"blueprint-history", "--limit=0"}, {"blueprint-history", "--limit=101"}, {"blueprint-history", "--cursor="}, {"blueprints", "--limit=1"},
	} {
		workspaceRun(t, true, "", append([]string{"--workspace", "demo"}, args...)...)
	}
	for _, body := range []string{`{"branch":"other"}`, `{"at":"2"}`, `{"selection":"private"}`, `{"token":"private"}`} {
		workspaceRun(t, true, body, "--workspace", "demo", "--branch", "side", "blueprints", "-")
	}
	workspaceRun(t, true, applyBody, "--workspace", "demo", "--branch", "main", "blueprint-apply")
	workspaceRun(t, true, resolveBody, "--workspace", "demo", "--request-id", "changed", "blueprint-resolve")
	workspaceRun(t, true, resolveBody, "--workspace", "demo", "blueprint-preview")
	workspaceRun(t, true, applyBody, "--workspace", "demo", "blueprint-resolve")
	for _, body := range []string{previewBody, strings.Replace(applyBody, "true", "false", 1), strings.Replace(applyBody, "true", `"true"`, 1),
		strings.Replace(applyBody, "approved-secret", " ", 1), strings.Replace(applyBody, "selected-secret", "", 1),
		strings.Replace(applyBody, `"branch":`, `"token":"private","branch":`, 1)} {
		workspaceRun(t, true, body, "--workspace", "demo", "blueprint-apply")
	}
}

func TestBlueprintRedactsProofsOnFailure(t *testing.T) {
	serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusConflict)
		io.WriteString(w, `{"error":{"code":"VERSION_CONFLICT","detail":"selected-secret approved-secret author-secret","written":false}}`)
	})
	t.Setenv(authorToken, "author-secret")
	msg := workspaceRun(t, true, applyBody, "--workspace", "demo", "blueprint-apply")
	guideContains(t, msg, "VERSION_CONFLICT", "written=false")
	if strings.Contains(msg, "secret") {
		t.Fatal("credential leak")
	}
}
