package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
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
	for _, game := range []string{"", "game-secret"} {
		t.Run("game="+game, func(t *testing.T) {
			var calls atomic.Int32
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				if r.Method != "POST" || r.URL.Path != authorURL+"apply" || r.Header.Get("Authorization") != "Bearer creator-secret" {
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
			if game == "" {
				unsetEnv(t, "STORY_TOKEN")
			}
			t.Setenv("STORY_AUTHOR_TOKEN", "creator-secret")
			invoke(t, "", "核对结果\n", "--save", "雨 天", "--branch", "出门", "--request-id", "weather-1",
				"author", "apply", version, "--approval", approval, file)
			if calls.Load() != 1 {
				t.Error("apply must not look up a save, preview or retry")
			}
		})
	}
}

func TestAuthorValidation(t *testing.T) {
	serveRaw(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected request") })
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
	unsetEnv(t, "STORY_TOKEN")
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

func TestLocalAuthorLostResponseAndReplay(t *testing.T) {
	var calls atomic.Int32
	var originalID atomic.Value
	serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
		n := calls.Add(1)
		session := "first-session"
		if n > 5 {
			session = "second-session"
		}
		body, _ := io.ReadAll(r.Body)
		auth := r.Header.Get("Authorization")
		if n != 1 && n != 6 && r.Method != "POST" {
			t.Error("expected POST")
		}
		switch n {
		case 1, 6:
			if r.URL.Path != configStep.path || auth != "" {
				t.Error("expected anonymous config request")
			}
			io.WriteString(w, configStep.reply)
		case 2, 7:
			if r.URL.Path != "/api/v1/auth/local" || auth != "" || string(body) != `{"cli":true}` {
				t.Error("expected local login")
			}
			fmt.Fprintf(w, `{"token":%q,"expires_at":%d}`, session, time.Now().Unix()+300)
		case 3, 4, 8:
			var fields map[string]json.RawMessage
			if json.Unmarshal(body, &fields) != nil || auth != "Bearer "+session {
				t.Error("invalid submission or session")
			}
			var id string
			if json.Unmarshal(fields["request_id"], &id) != nil || !validHex(id, 32) ||
				string(fields["draft"]) != draftJSON || string(fields["approval"]) != `"`+approval+`"` || string(fields["version"]) != `"`+version+`"` {
				t.Error("missing or changed business request")
			}
			if n == 3 {
				originalID.Store(id)
				if r.URL.Path != authorURL+"confirm" || len(fields) != 5 || string(fields["confirm"]) != "true" {
					t.Error("expected explicit confirmation on first submission")
				}
				io.WriteString(w, `{"confirmation":"private-proof"}`)
				return
			}
			if r.URL.Path != authorURL+"apply" || id != originalID.Load() {
				t.Error("expected apply with original request_id")
			}
			if n == 4 {
				if len(fields) != 5 || string(fields["confirmation"]) != `"private-proof"` {
					t.Error("missing proof on first submission")
				}
				w.Header().Set("Content-Length", "50") // response lost after publication
				return
			}
			if len(fields) != 4 {
				t.Error("replay must not include a confirmation")
			}
			w.Header().Set("Idempotency-Replayed", "true")
			io.WriteString(w, receipt)
		case 5, 9:
			if r.URL.Path != "/api/v1/auth/logout" || auth != "Bearer "+session || string(body) != `{}` {
				t.Error("expected logout")
			}
			w.WriteHeader(503)
		default:
			t.Error("unexpected retry")
		}
	})
	args := []string{"--save", "雨 天", "--branch", "出门", "author", "apply", version, "--approval", approval}
	msg := failure(t, draftJSON, args...)
	id, ok := originalID.Load().(string)
	if !ok || !strings.Contains(msg, id) || strings.Contains(msg, "private-proof") || calls.Load() != 5 {
		t.Fatal(msg)
	}
	invoke(t, draftJSON, receipt, append([]string{"--json", "--request-id", id}, args...)...)
	if calls.Load() != 9 {
		t.Fatal("expected logout after replay")
	}
}

func TestLocalAuthorReplayMiss(t *testing.T) {
	const body = `{"approval":"` + approval + `","draft":` + draftJSON + `,"request_id":"old-id","version":"` + version + `"}`
	serveSteps(t, sessionSteps("new-session", exchange{"POST", authorURL + "apply", "new-session", body, 403, `{"detail":"confirmation_required"}`})...)
	msg := failure(t, draftJSON, "--save", "雨 天", "--branch", "出门", "--request-id", "old-id", "author", "apply", version, "--approval", approval)
	for _, hint := range []string{"403", "confirmation_required", "old-id", "author history", "在途请求", "重新预演"} {
		if !strings.Contains(msg, hint) {
			t.Fatal(msg)
		}
	}
}

func TestLocalAuthorConfirmationFailure(t *testing.T) {
	for _, status := range []int{200, 403} {
		t.Run(fmt.Sprint(status), func(t *testing.T) {
			var calls atomic.Int32
			serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
				switch calls.Add(1) {
				case 1:
					io.WriteString(w, configStep.reply)
				case 2:
					fmt.Fprintf(w, `{"token":"local-session","expires_at":%d}`, time.Now().Unix()+300)
				case 3:
					if r.URL.Path != authorURL+"confirm" {
						t.Error("expected confirmation")
					}
					w.WriteHeader(status)
					io.WriteString(w, `{"detail":"local-session"}`)
				case 4:
					if r.URL.Path != "/api/v1/auth/logout" {
						t.Error("expected logout, not apply")
					}
				default:
					t.Error("unexpected request after failed confirmation")
				}
			})
			msg := failure(t, draftJSON, "--save", "雨 天", "--branch", "出门", "author", "apply", version, "--approval", approval)
			if calls.Load() != 4 || strings.Contains(msg, "local-session") {
				t.Fatal(msg)
			}
		})
	}
}
