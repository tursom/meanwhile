package main

import (
	"encoding/json"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
)

const (
	draftJSON = `{"intent":"放晴","operations":[{"op":"status","id":"test","target":"world","label":"晴朗"}]}`
	version   = "0123456789abcdef"
	approval  = version + version + version + version
	authorURL = root + "/雨 天/branches/出门/author/"
	receipt   = `{"text":"核对结果","save":"雨 天","branch":"出门","node":1,"step":1,"version":"` + version + `"}`
)

func TestAuthorRead(t *testing.T) {
	preview := strings.TrimSuffix(receipt, "}") + `,"approval":"` + approval + `","extra":true}`
	var calls atomic.Int32
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer game-secret" {
			t.Error("expected gameplay credentials only")
		}
		switch calls.Add(1) {
		case 1:
			data, _ := io.ReadAll(r.Body)
			if r.Method != "POST" || r.URL.Path != authorURL+"preview" || string(data) != `{"draft":`+draftJSON+`}` {
				t.Errorf("unexpected preview: %s %s", r.RequestURI, data)
			}
			io.WriteString(w, preview)
		case 2, 3:
			limit := "20"
			if calls.Load() == 3 {
				limit = "2"
			}
			if r.Method != "GET" || r.URL.Path != authorURL+"history" || r.URL.RawQuery != "limit="+limit {
				t.Errorf("unexpected history: %s", r.RequestURI)
			}
			io.WriteString(w, receipt)
		default:
			t.Error("unexpected request")
		}
	})
	t.Setenv("STORY_SAVE", "雨 天")
	t.Setenv("STORY_BRANCH", "出门")
	t.Setenv("STORY_TOKEN", "game-secret")
	t.Setenv("STORY_ADMIN_TOKEN", "admin-secret")
	t.Setenv("STORY_AUTHOR_TOKEN", "creator-secret")
	invoke(t, draftJSON, preview, "--json", "author", "preview")
	invoke(t, "", "核对结果\n", "author", "history")
	invoke(t, "", receipt, "--json", "author", "history", "--limit", "2")
}

func TestAuthorApply(t *testing.T) {
	file := filepath.Join(t.TempDir(), "草稿.json")
	if err := os.WriteFile(file, []byte(draftJSON), 0600); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct{ game, admin, creator, want string }{
		{"", "", "", ""}, {"game", "admin", "", "Bearer admin"}, {"game", "admin", "creator", "Bearer creator"},
	} {
		t.Run(tc.want, func(t *testing.T) {
			var calls atomic.Int32
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				if r.Method != "POST" || r.URL.Path != authorURL+"apply" || r.Header.Get("Authorization") != tc.want {
					t.Errorf("wrong route or token: %s", r.RequestURI)
				}
				var body map[string]json.RawMessage
				if json.NewDecoder(r.Body).Decode(&body) != nil || len(body) != 4 || string(body["draft"]) != draftJSON ||
					string(body["version"]) != `"`+version+`"` || string(body["approval"]) != `"`+approval+`"` ||
					string(body["request_id"]) != `"weather-1"` {
					t.Errorf("bad submission: %s", body)
				}
				io.WriteString(w, receipt)
			})
			t.Setenv("STORY_TOKEN", tc.game)
			t.Setenv("STORY_ADMIN_TOKEN", tc.admin)
			t.Setenv("STORY_AUTHOR_TOKEN", tc.creator)
			invoke(t, "", "核对结果\n", "--save", "雨 天", "--branch", "出门", "--request-id", "weather-1",
				"author", "apply", version, "--approval", approval, file)
			if calls.Load() != 1 {
				t.Error("apply must not look up a save, preview or retry")
			}
		})
	}
}

func TestAuthorValidation(t *testing.T) {
	serve(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected request") })
	apply := []string{"author", "apply", version, "--approval", approval}
	failure(t, draftJSON, apply...)
	t.Setenv("STORY_SAVE", "s")
	failure(t, draftJSON, apply...)
	t.Setenv("STORY_BRANCH", "main")
	for _, args := range [][]string{
		{}, {"unknown"}, {"preview", "--approval", approval}, {"history", "--limit", "0"}, {"history", "--limit=101"},
		{"apply"}, {"apply", version}, {"apply", version, "--approval"}, {"apply", version, "--approval", "bad"},
		{"apply", "bad", "--approval", approval}, {"apply", version, "--approval", approval, "-", "--regenerate"},
	} {
		failure(t, draftJSON, append([]string{"author"}, args...)...)
	}
	failure(t, draftJSON, append([]string{"--request-id", "invalid:id!"}, apply...)...)
	failure(t, `[]`, apply...)
	failure(t, `{} {}`, "author", "preview")
	t.Setenv("STORY_TOKEN", "game")
	failure(t, draftJSON, apply...)
	t.Setenv("STORY_ADMIN_TOKEN", "game")
	t.Setenv("STORY_AUTHOR_TOKEN", "game")
	failure(t, draftJSON, apply...)
}

func TestAuthorFailure(t *testing.T) {
	var calls atomic.Int32
	ids := make(chan string, 1)
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		switch calls.Add(1) {
		case 1:
			io.WriteString(w, receipt) // missing approval
		case 2:
			var body struct {
				ID string `json:"request_id"`
			}
			json.NewDecoder(r.Body).Decode(&body)
			ids <- body.ID
			w.WriteHeader(http.StatusConflict)
			io.WriteString(w, `{"detail":"冲突 Bearer creator-secret"}`)
		default:
			t.Error("unexpected retry")
		}
	})
	t.Setenv("STORY_AUTHOR_TOKEN", "creator-secret")
	t.Setenv("STORY_SAVE", "雨 天")
	t.Setenv("STORY_BRANCH", "出门")
	failure(t, draftJSON, "author", "preview")
	msg := failure(t, draftJSON, "author", "apply", version, "--approval", approval, "-")
	if calls.Load() != 2 || !strings.Contains(msg, "409") || strings.Contains(msg, "creator-secret") {
		t.Fatal(msg)
	}
	if id := <-ids; !validHex(id, 32) || !strings.Contains(msg, id) {
		t.Fatalf("missing request_id %q: %s", id, msg)
	}
}
