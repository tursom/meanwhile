package flow

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"

	"mw/internal/gen"
	"mw/internal/render"
)

// Exercise the CLI across separate sessions with synthetic HTTP envelopes.
// An unexpected implicit refresh before a destructive call fails the script.
type managementStep struct {
	method, path, body, response string
}

func managementScript(t *testing.T, steps ...managementStep) func(bool, ...string) string {
	t.Helper()
	pending := make(chan managementStep, len(steps))
	for _, step := range steps {
		pending <- step
	}
	close(pending)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		step, ok := <-pending
		if !ok {
			t.Errorf("unexpected %s %s", r.Method, r.URL)
			http.Error(w, "unexpected", 500)
			return
		}
		want := strings.Replace(step.path, "{id}", "world", 1)
		if step.method != r.Method || want != r.RequestURI {
			t.Errorf("got %s %s, want %s %s", r.Method, r.RequestURI, step.method, want)
		}
		purpose := "manage"
		if step.path == gen.WorkspacesIdBlueprintsPreviewPath || step.path == gen.WorkspacesIdBlueprintsApplyPath {
			purpose = "author"
		}
		if r.Header.Get("Authorization") != "Bearer test-"+purpose+"-secret" {
			t.Errorf("wrong credential for %s", step.path)
		}
		if step.body == "" {
			if r.ContentLength != 0 {
				t.Error("unexpected request body")
			}
		} else {
			got, want := json.NewDecoder(r.Body), json.NewDecoder(strings.NewReader(step.body))
			got.UseNumber()
			want.UseNumber()
			var a, b obj
			if got.Decode(&a) != nil || want.Decode(&b) != nil || !reflect.DeepEqual(a, b) {
				t.Errorf("%s: got %#v, want %#v", r.URL, a, b)
			}
		}
		w.Header().Set("Content-Type", "application/json")
		if strings.HasPrefix(step.response, `{"error":`) {
			w.WriteHeader(http.StatusConflict)
		}
		_, _ = w.Write([]byte(step.response))
	}))
	t.Cleanup(func() {
		server.Close()
		if len(pending) != 0 {
			t.Errorf("%d requests not sent", len(pending))
		}
	})
	for key, value := range map[string]string{
		"MW_URL": server.URL, "MW_SESSION_DIR": filepath.Join(t.TempDir(), "sessions"), "MW_SESSION": "default",
		"MW_WORKSPACE": "world", "MW_BRANCH": "a&b", "MW_TOKEN": "", "MW_COLLAB_TOKEN": "",
		"MW_MANAGE_TOKEN": "test-manage-secret", "MW_AUTHOR_TOKEN": "test-author-secret",
	} {
		t.Setenv(key, value)
	}
	return func(success bool, args ...string) string {
		t.Helper()
		var out, stderr bytes.Buffer
		code := Run(args, strings.NewReader(""), &out, &stderr)
		if success != (code == 0) {
			t.Fatalf("%v: exit %d: %s%s", args, code, out.String(), stderr.String())
		}
		text := out.String() + stderr.String()
		for _, secret := range []string{"private-", "test-manage-secret", "test-author-secret", `"selection":`, `"approval":`, `"delete_token":`} {
			if strings.Contains(text, secret) {
				t.Fatal("credential leaked")
			}
		}
		return text
	}
}

func TestManageListCatalogCreate(t *testing.T) {
	const catalog = `{"revision":"lib","packs":[{"id":"base","version":1,"requires":[]},{"id":"extra","version":2,"guide":{"title":"Title","focus":{"x":{"type":"ref(node)","default":"needed"}}}}]}`
	run := managementScript(t,
		managementStep{"GET", gen.WorkspacesPath, "", `{"workspaces":["world"]}`},
		managementStep{"GET", gen.WorkspacesIdPath, "", `{"id":"world","branches":{"a&b":9},"branch_locks":{"a&b":"lock"},"delete_token":"private-1"}`},
		managementStep{"GET", gen.WorkspacesIdBlueprintsPath + "?at=9&branch=a%26b", "", `{"roots":["base"]}`},
		managementStep{"GET", gen.WorkspacesIdStudioPath + "?at=9&branch=a%26b", "", `{"guide":{"titles":{"base":"Locked\n--- injected\u202e"}}}`},
		managementStep{"GET", gen.LibraryPacksPath, "", catalog},
		managementStep{"GET", gen.LibraryPacksPath, "", catalog},
		managementStep{"POST", gen.WorkspacesPath, `{"id":"new","packs":["base","extra"],"initial_nodes":{"s":["needed","n"],"t":["m"]}}`, `{"id":"new","branches":{"main":1},"delete_token":"private-2"}`},
	)
	t.Setenv("MW_WORKSPACE", "")
	text := run(true, "list")
	if !strings.Contains(text, "Locked") || !strings.Contains(text, "look") || strings.Contains(text, "\n--- injected") || strings.Contains(text, "\u202e") {
		t.Fatal(text)
	}
	if text := run(true, "catalog"); !strings.Contains(text, "Title") || !strings.Contains(text, "base") {
		t.Fatal(text)
	}
	run(false, "create", "new", "--pack", "base", "--node", "no-scope")
	if text := run(false, "create", "new", "--pack", "extra"); !strings.Contains(text, "needed") {
		t.Fatal(text)
	}
	text = run(true, "create", "new", "--pack", "base", "--pack", "extra", "--node", "s:needed", "--node", "s:n", "--node", "t:m")
	if !strings.Contains(text, "new") || !strings.Contains(text, "look") {
		t.Fatal(text)
	}
}

func TestManageShowIsOnlyDeleteConfirmationSource(t *testing.T) {
	const snapshot = `{"id":"world","branches":{"main":1,"a&b":9007199254740993},"delete_token":"private-delete"}`
	run := managementScript(t,
		managementStep{"GET", gen.WorkspacesIdPath, "", snapshot},
		managementStep{"GET", gen.WorkspacesIdPath, "", snapshot},
		managementStep{"DELETE", gen.WorkspacesIdPath, `{"branch":"a&b","expected_rev":9007199254740993,"confirm":true,"delete_token":"private-delete"}`, `{"id":"world","revision":9007199254740993}`},
	)
	run(true, "branches")
	run(false, "delete", "--confirm")
	if s := run(true, "--json", "show"); !strings.Contains(s, "main") || !strings.Contains(s, "9007199254740993") {
		t.Fatal(s)
	}
	run(false, "delete")
	run(false, "--branch", "main", "delete", "--confirm")
	run(false, "--session", "other", "delete", "--confirm")
	run(true, "delete", "--confirm")
	run(false, "delete", "--confirm")
}

func TestManagePositionsAndHistory(t *testing.T) {
	const named = `{"branch":"a&b","name":"new","expected_rev":7,"at":0}`
	const position = `{"branch":"a&b","revision":8}`
	run := managementScript(t,
		managementStep{"GET", gen.WorkspacesIdTimelinePath + "?branch=a%26b&limit=1", "", `{"entries":[{"revision":7}]}`},
		managementStep{"POST", gen.WorkspacesIdForkPath, named, `{"branch":"new","revision":9}`},
		managementStep{"POST", gen.WorkspacesIdBranchesPath, named, `{"branch":"new","revision":9}`},
		managementStep{"POST", gen.WorkspacesIdTagPath, named, `{"tag":"new","revision":0}`},
		managementStep{"POST", gen.WorkspacesIdCopyPath, named, `{"id":"new","branches":{"main":0}}`},
		managementStep{"POST", gen.WorkspacesIdArchivePath, `{"branch":"a&b","expected_rev":7,"name":"backup"}`, `{"archive":"backup","revision":7}`},
		managementStep{"POST", gen.WorkspacesIdRestorePath, `{"branch":"a&b","expected_rev":7,"archive":"backup","name":"new"}`, `{"id":"new","branches":{"main":7}}`},
		managementStep{"POST", gen.WorkspacesIdUndoPath, `{"branch":"a&b","expected_rev":7}`, position},
		managementStep{"GET", gen.WorkspacesIdTimelinePath + "?branch=a%26b&cursor=a%26b%3A1&limit=2", "", `{"entries":[{"revision":1,"parent_rev":0}]}`},
		managementStep{"GET", gen.WorkspacesIdBlueprintsPath + "?at=0&branch=a%26b", "", `{"revision":0,"packages":[{"id":"base"}]}`},
		managementStep{"GET", gen.WorkspacesIdBlueprintsHistoryPath + "?branch=a%26b&limit=1", "", `{"entries":[],"next_cursor":"a&b:1"}`},
	)
	run(false, "archive", "x", "--at", "1")
	run(false, "undo", "--expected-rev", "-1")
	run(false, "tag", "x", "--at", "1", "--at", "2")
	run(false, "blueprint-history", "--limit", "101")
	run(true, "fork", "new", "--at", "0")
	for _, cmd := range []string{"branches", "tag", "copy"} {
		run(true, cmd, "new", "--expected-rev", "7", "--at", "0")
	}
	run(true, "archive", "backup", "--expected-rev", "7")
	run(true, "restore", "backup", "new", "--expected-rev", "7")
	run(true, "undo", "--expected-rev", "7")
	run(true, "timeline", "--limit", "2", "--cursor", "a&b:1")
	run(true, "blueprints", "--at", "0")
	r := render.Renderer{Prefix: []string{"client/mw", "--url", os.Getenv("MW_URL"), "--workspace", "world", "--branch", "a&b"}}
	next := r.Cmd("blueprint-history", "--cursor", "a&b:1", "--limit", "1")
	if s := run(true, "blueprint-history", "--limit", "1"); !strings.Contains(s, next) {
		t.Fatal(s)
	}
}

func TestManageEvolveProofsAndRetry(t *testing.T) {
	const candidates = `{"revision":7,"lock_id":"source","candidates":[{"id":"p","version":2,"op":"add","digest":"doc"}]}`
	const draft = `{"branch":"a&b","expected_rev":7,"source_lock_id":"source","request_id":"req","changes":[{"id":"p","version":2,"op":"add","candidate_digest":"doc"}]}`
	const selected = `{"draft":` + draft + `,"selection":"private-selection"`
	const apply = selected + `,"approval":"private-approval","confirm":true}`
	run := managementScript(t,
		managementStep{"GET", gen.WorkspacesIdBlueprintsUpdatesPath + "?branch=a%26b", "", candidates},
		managementStep{"GET", gen.WorkspacesIdBlueprintsUpdatesPath + "?branch=a%26b", "", candidates},
		managementStep{"POST", gen.WorkspacesIdBlueprintsResolvePath, `{"draft":` + draft + `}`, `{"status":"resolved","selection":"private-selection","target_lock_id":"dest"}`},
		managementStep{"POST", gen.WorkspacesIdBlueprintsPreviewPath, selected + `}`, `{"status":"ready","approval":"private-approval","revision":7,"source_lock_id":"source","target_lock_id":"dest","report_digest":"report","effects":{"instances_changed":3}}`},
		managementStep{"POST", gen.WorkspacesIdBlueprintsApplyPath, apply, `{"error":{"code":"INTERNAL_ERROR","written":null,"detail":"uncertain"}}`},
		managementStep{"POST", gen.WorkspacesIdBlueprintsApplyPath, apply, `{"status":"committed","branch":"a&b","request_id":"req","revision":9,"source_lock_id":"source","target_lock_id":"dest","report_digest":"report","replayed":true}`},
	)
	run(false, "evolve", "preview")
	run(true, "blueprint-updates")
	run(true, "--json", "--request-id", "req", "evolve", "resolve", "add", "p@2")
	run(false, "evolve", "apply", "--confirm")
	if s := run(true, "evolve", "preview"); !strings.Contains(s, "instances_changed") || !strings.Contains(s, "--confirm") {
		t.Fatal(s)
	}
	run(false, "evolve", "apply")
	run(false, "--request-id", "other", "evolve", "apply", "--confirm")
	run(false, "evolve", "apply", "--confirm")
	run(false, "evolve", "resolve", "undo_blueprint")
	run(false, "evolve", "preview")
	run(true, "evolve", "apply", "--confirm")
	run(false, "evolve", "apply", "--confirm")
}

func TestManageEvolveRejectsStaleApprovals(t *testing.T) {
	const draft = `{"branch":"a&b","expected_rev":1,"request_id":"undo","source_lock_id":"old","changes":[{"op":"undo_blueprint"}]}`
	const preview = `{"draft":` + draft + `,"selection":"private-s"}`
	const ready = `{"status":"ready","revision":1,"source_lock_id":"old","target_lock_id":"new","approval":"private-a","report_digest":"report"}`
	run := managementScript(t,
		managementStep{"GET", gen.WorkspacesIdBlueprintsPath + "?branch=a%26b", "", `{"revision":1,"lock_id":"old"}`},
		managementStep{"POST", gen.WorkspacesIdBlueprintsResolvePath, `{"draft":` + draft + `}`, `{"status":"resolved","selection":"private-s","target_lock_id":"new"}`},
		managementStep{"POST", gen.WorkspacesIdBlueprintsPreviewPath, preview, ready},
		managementStep{"POST", gen.WorkspacesIdBlueprintsPreviewPath, preview, `{"status":"blocked","blockers":["blocked"]}`},
		managementStep{"POST", gen.WorkspacesIdBlueprintsPreviewPath, preview, ready},
	)
	run(true, "--request-id", "undo", "evolve", "resolve", "undo_blueprint")
	run(true, "--json", "evolve", "preview")
	if s := run(true, "evolve", "preview"); !strings.Contains(s, "blocked") || strings.Contains(s, "--confirm") {
		t.Fatal(s)
	}
	run(false, "evolve", "apply", "--confirm")
	run(true, "evolve", "preview")
	run(false, "evolve", "resolve", "@-")
	run(false, "evolve", "apply", "--confirm")
}

func TestManageDraftInputs(t *testing.T) {
	candidates := []any{obj{"id": "p", "op": "upgrade", "version": json.Number("2"), "digest": "two"}, obj{"id": "p", "op": "upgrade", "version": json.Number("3"), "digest": "three"}}
	for _, args := range [][]string{{"upgrade", "p"}, {"upgrade", "p@2", "upgrade", "p@3"}, {"add", "p@2"}, {"undo_blueprint", "p"}} {
		if _, err := candidateChanges(args, candidates); err == nil {
			t.Fatalf("accepted %v", args)
		}
	}
	const draft = `{"expected_rev":0,"source_lock_id":"lock","changes":[{"op":"undo_blueprint"}]}`
	if _, err := readBlueprintDraft("@-", strings.NewReader(draft)); err != nil {
		t.Fatal(err)
	}
	for _, invalid := range []string{draft + "{}", `{"draft":` + draft + `,"selection":"injected"}`, `{"token":"bad"}`} {
		if _, err := readBlueprintDraft("@-", strings.NewReader(invalid)); err == nil {
			t.Fatal("accepted invalid draft")
		}
	}
}
