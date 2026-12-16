package main

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"
)

const (
	workshopID   = "562b1b12-73ad-48a9-b3de-5f1315a5fd30"
	planReply    = `{"plan_id":"` + workshopID + `","size":9007199254740993}`
	install      = `{"action":"install","profile_id":"demo","source":"community","roots":["alice/magic@1.0.0","bob/ui@2.0.1"]}`
	crossInstall = `{"action":"install","profile_id":"demo","source":"community","roots":["alice/magic@1.0.0","extra:bob/ui@2.0.1"],"overrides":{"shared":"extra","base":"community"}}`
	publish      = `{"source":"community","namespace":"alice","id":"magic","license":"MIT","rating":"teen","description":"示例"}`
	bundle       = `{"source":"community","profile_id":"demo","lock_id":"` + approval + `","namespace":"alice","id":"suite","version":"1.0.0","license":"MIT","rating":"teen","description":"整合包"}`
)

func TestWorkshopRequests(t *testing.T) {
	file := filepath.Join(t.TempDir(), "plan.json")
	if err := os.WriteFile(file, []byte(install), 0600); err != nil {
		t.Fatal(err)
	}
	bound := strings.TrimSuffix(publish, "}") + `,"bindings":{"shared":"bob"}}`
	document := `{"format":"workshop.lock/1","source":"community","roots":["extra:bob/ui@2.0.1"],"overrides":{"shared":"extra"},"extra":9007199254740993}`
	exportFile := filepath.Join(t.TempDir(), "export.json")
	if err := os.WriteFile(exportFile, []byte(document), 0600); err != nil {
		t.Fatal(err)
	}
	importBody := `{"profile_id":"copy","document":` + document + `}`
	importReply := `{"plan_id":"` + workshopID + `","action":"install","profile_id":"copy"}`
	updates := `{"items":[{"current":"alice/magic@1.0.0","latest":"alice/magic@1.1.0"}],"roots":["alice/magic@1.1.0","extra:bob/ui@2.0.1"]}`
	preview := `{"plan_id":"` + workshopID + `","raw":"id: magic\n","requires":{"shared":{"namespace":"bob","version":"1.0.0","sha256":"` + approval + `"}},"version":"1.0.0"}`
	for _, tc := range []struct {
		args                     []string
		path, input, body, reply string
	}{
		{[]string{"profiles"}, "/profiles", "", "", `[{"id":"demo"}]`},
		{[]string{"export", "组合 A", approval}, "/profiles/" + url.PathEscape("组合 A") + "/export?lock_id=" + approval, "", "", document},
		{[]string{"export", "demo", "--lock-id=" + approval}, "/profiles/demo/export?lock_id=" + approval, "", "", document},
		{[]string{"import-preview", "copy", exportFile}, "/import/preview", "not stdin", importBody, importReply},
		{[]string{"import-preview", "copy"}, "/import/preview", document, importBody, importReply},
		{[]string{"import-preview", "copy", "-"}, "/import/preview", document, importBody, importReply},
		{[]string{"updates", "demo", approval}, "/profiles/demo/updates?lock_id=" + approval, "", "", updates},
		{[]string{"updates", "demo", "--lock-id", approval}, "/profiles/demo/updates?lock_id=" + approval, "", "", `{"items":[],"roots":[]}`},
		{[]string{"search", "community"}, "/search?cursor=&q=&source=community", "", "", `{"items":[]}`},
		{[]string{"search", "社区", "魔法 &+?#", "--cursor", "a/+=&"}, "/search?" + url.Values{
			"source": {"社区"}, "q": {"魔法 &+?#"}, "cursor": {"a/+=&"},
		}.Encode(), "", "", `{"items":[],"next_cursor":null}`},
		{[]string{"plan", "install", "demo", "community", "alice/magic@1.0.0", "bob/ui@2.0.1"}, "/plans", "", install, planReply},
		{[]string{"plan", "install", "demo", "community", "alice/magic@1.0.0", "extra:bob/ui@2.0.1", "--override", "shared=extra", "--override=base=community"}, "/plans", "", crossInstall, planReply},
		{[]string{"plan", "-"}, "/plans", crossInstall, crossInstall, planReply},
		{[]string{"plan", "rollback", "demo"}, "/plans", "", `{"action":"rollback","profile_id":"demo"}`, planReply},
		{[]string{"plan", "remove", "demo"}, "/plans", "", `{"action":"remove","profile_id":"demo"}`, planReply},
		{[]string{"plan", file}, "/plans", "not stdin", install, planReply},
		{[]string{"plan"}, "/plans", install, install, planReply},
		{[]string{"apply", workshopID}, "/plans/" + workshopID + "/apply", "", `{}`, `{"applied":true}`},
		{[]string{"publish-preview"}, "/publish/preview", publish, publish, preview},
		{[]string{"publish-preview", "-"}, "/publish/preview", bound, bound, preview},
		{[]string{"bundle-preview", "-"}, "/bundles/preview", bundle, bundle, preview},
		{[]string{"publish-confirm", workshopID}, "/publish/" + workshopID + "/confirm", "", `{}`, `{"published":true}`},
		{[]string{"operation", workshopID}, "/operations/" + workshopID, "", "", `{"status":"done"}`},
	} {
		t.Run(strings.Join(tc.args, " "), func(t *testing.T) {
			var calls atomic.Int32
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				if r.Header.Get("Authorization") != "Bearer manage-secret" || r.RequestURI != "/api/v1/workshop"+tc.path {
					t.Errorf("unexpected credentials or route: %s", r.RequestURI)
				}
				data, _ := io.ReadAll(r.Body)
				if tc.body == "" {
					if r.Method != "GET" || len(data) != 0 {
						t.Error("expected GET without body")
					}
				} else {
					var got, want map[string]any
					dec := json.NewDecoder(bytes.NewReader(data))
					dec.UseNumber()
					expected := json.NewDecoder(strings.NewReader(tc.body))
					expected.UseNumber()
					if r.Method != "POST" || r.Header.Get("Content-Type") != "application/json" ||
						!json.Valid(data) || dec.Decode(&got) != nil || expected.Decode(&want) != nil || !reflect.DeepEqual(got, want) {
						t.Errorf("unexpected request: %s %s", r.Method, data)
					}
				}
				io.WriteString(w, tc.reply)
			})
			t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
			t.Setenv("STORY_TOKEN", "game-secret")
			t.Setenv("STORY_AUTHOR_TOKEN", "author-secret")
			invoke(t, tc.input, tc.reply, append([]string{"--json", "workshop"}, tc.args...)...)
			if calls.Load() != 1 {
				t.Fatal("unexpected save lookup, confirmation or retry")
			}
		})
	}
}

func TestWorkshopValidation(t *testing.T) {
	serveRaw(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected HTTP request") })
	t.Setenv("STORY_TOKEN", "game-secret")
	t.Setenv("STORY_AUTHOR_TOKEN", "author-secret")
	if msg := failure(t, "", "workshop", "profiles"); !strings.Contains(msg, "STORY_MANAGE_TOKEN") {
		t.Fatal(msg)
	}
	t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
	failure(t, "", "--request-id", "id", "workshop", "apply", workshopID)
	if msg := failure(t, "", "workshop", "plan", "install"); !strings.Contains(msg, "用法") {
		t.Fatal(msg)
	}
	for _, args := range [][]string{
		{}, {"unknown"}, {"profiles", "extra"}, {"search"}, {"search", "https://example.org"}, {"search", "s", "--cursor"},
		{"export", "demo"}, {"export", "../demo", approval}, {"export", "demo", "bad"},
		{"export", "demo", "--lock-id", "--lock-id=" + approval},
		{"updates", "", approval}, {"updates", "demo", approval, "extra"}, {"updates", "demo", "--lock-id", strings.ToUpper(approval)},
		{"import-preview"}, {"import-preview", "../demo"}, {"import-preview", "demo", "-", "--yes"},
		{"plan", "install", "p", "s"}, {"plan", "install", "p", "s", "magic@1.0.0"}, {"plan", "remove", "p", "extra"},
		{"plan", "install", "p", "s", ":alice/pkg@1.0.0"}, {"plan", "install", "p", "s", "s:s:alice/pkg@1.0.0"},
		{"plan", "install", "p", "s", "alice/pkg@1.0.0", "--override"}, {"plan", "install", "p", "s", "--override", "pkg=s"},
		{"plan", "install", "p", "s", "alice/pkg@1.0.0", "--override", "pkg=s", "--override", "pkg=x"},
		{"apply"}, {"apply", workshopID + "/apply"}, {"publish-confirm", "../bad"}, {"operation", strings.ReplaceAll(workshopID, "-", "")},
		{"apply", workshopID, "--yes"}, {"publish-preview", "--confirm"}, {"publish-confirm", workshopID, "extra"},
	} {
		failure(t, `{}`, append([]string{"workshop"}, args...)...)
	}
	for _, input := range []string{`[]`, `{} {}`, `{"action":"remove"}`, `{"action":"other","profile_id":"demo"}`,
		`{"action":"remove","profile_id":"demo","overrides":{}}`, `{"action":"rollback","profile_id":"demo","overrides":{"pkg":"extra"}}`,
		strings.Replace(crossInstall, `"shared"`, `"alice/shared"`, 1), strings.Replace(crossInstall, `"extra"`, `"https://example.org"`, 1),
		strings.Replace(install, "install", "rollback", 1), strings.Replace(install, "alice/magic", "alice/magic@", 1)} {
		failure(t, input, "workshop", "plan")
	}
	for _, input := range []string{`null`, `[]`, `{} {}`, "\xff"} {
		failure(t, input, "workshop", "import-preview", "demo")
	}
	for _, input := range []string{publish, strings.Replace(bundle, "demo", "..", 1), strings.Replace(bundle, approval, "bad", 1),
		strings.Replace(bundle, "1.0.0", "01.0.0", 1), strings.Replace(bundle, "teen", "bad", 1),
		strings.TrimSuffix(bundle, "}") + `,"bindings":{}}`, strings.TrimSuffix(bundle, "}") + `,"confirm":true}`} {
		failure(t, input, "workshop", "bundle-preview")
	}
	for _, input := range []string{`null`, `{}`, publish + `{}`, strings.Replace(publish, "teen", "invalid", 1),
		strings.TrimSuffix(publish, "}") + `,"bindings":{"shared":1}}`, strings.TrimSuffix(publish, "}") + `,"confirm":true}`} {
		failure(t, input, "workshop", "publish-preview")
	}
}

func TestWorkshopPreviewFields(t *testing.T) {
	prefix := `{"plan_id":"` + workshopID + `","raw":"id: magic","version":"1.0.0"`
	for _, cmd := range []string{"publish-preview", "bundle-preview"} {
		for _, body := range []string{prefix + `}`, prefix + `,"requires":null}`,
			prefix + `,"requires":{"shared":{"namespace":"bob","version":"1.0.0","sha256":"bad"}}}`} {
			if checkWorkshopReply(cmd, json.RawMessage(body)) == nil {
				t.Errorf("%s accepted incomplete preview: %s", cmd, body)
			}
		}
		if err := checkWorkshopReply(cmd, json.RawMessage(prefix+`,"requires":{}}`)); err != nil {
			t.Fatal(err)
		}
	}
	for cmd, replies := range map[string][]string{
		"export":         {`[]`, `null`},
		"import-preview": {`{"action":"install"}`, planReply, `{"plan_id":"` + workshopID + `","action":"remove"}`},
		"updates": {`{"items":[]}`, `{"items":null,"roots":[]}`, `{"items":[{"current":"1.0.0"}],"roots":[]}`,
			`{"items":[],"roots":["invalid"]}`, `{"items":[],"roots":null}`},
	} {
		for _, body := range replies {
			if checkWorkshopReply(cmd, json.RawMessage(body)) == nil {
				t.Errorf("%s accepted invalid reply: %s", cmd, body)
			}
		}
	}
}

func TestWorkshopOutputAndErrors(t *testing.T) {
	var calls atomic.Int32
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		switch calls.Add(1) {
		case 1:
			io.WriteString(w, planReply)
		case 2:
			io.WriteString(w, `{"plan_id":"bad"}`)
		case 3:
			io.WriteString(w, `{"error":"Bearer manage-secret"}`)
		case 4:
			w.WriteHeader(http.StatusConflict)
			io.WriteString(w, `{"detail":"冲突 Bearer manage-secret"}`)
		default:
			t.Error("unexpected request")
		}
	})
	t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
	t.Setenv("STORY_SAVE", "invalid/ignored")
	invoke(t, install, "{\n  \"plan_id\": \""+workshopID+"\",\n  \"size\": 9007199254740993\n}\n", "workshop", "plan")
	failure(t, publish, "workshop", "publish-preview")
	failure(t, "", "--json", "workshop", "profiles")
	msg := failure(t, "", "workshop", "publish-confirm", workshopID)
	if calls.Load() != 4 || !strings.Contains(msg, "409") || strings.Contains(msg, "manage-secret") {
		t.Fatal(msg)
	}
}
