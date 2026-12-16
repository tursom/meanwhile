package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"strconv"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func meReply(kind string) string {
	return fmt.Sprintf(`{"deployment_id":"deployment1","user_id":"user1","role":"admin","credential_id":"id-%s","credential_kind":"%s","expires_at":4102444800}`, kind, kind)
}

type exchange struct {
	method, path, token, body string
	status                    int
	reply                     string
}

func serveSteps(t *testing.T, steps ...exchange) {
	t.Helper()
	var calls atomic.Int32
	t.Cleanup(func() {
		if n := int(calls.Load()); n != len(steps) {
			t.Errorf("got %d requests, want %d", n, len(steps))
		}
	})
	serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
		i := int(calls.Add(1)) - 1
		if i >= len(steps) {
			t.Errorf("unexpected %s %s", r.Method, r.URL.Path)
			w.WriteHeader(500)
			return
		}
		step := steps[i]
		auth := ""
		if step.token != "" {
			auth = "Bearer " + step.token
		}
		body, _ := io.ReadAll(r.Body)
		if r.Method != step.method || r.URL.Path != step.path || r.Header.Get("Authorization") != auth ||
			string(body) != step.body || (step.body != "" && r.Header.Get("Content-Type") != "application/json") ||
			r.Header.Get("Origin") != "" || r.Header.Get("Sec-Fetch-Site") != "" {
			t.Errorf("unexpected request at step %d: %s %s", i, r.Method, r.URL.Path)
		}
		w.WriteHeader(step.status)
		io.WriteString(w, step.reply)
	})
}

var configStep = exchange{"GET", "/api/v1/auth/config", "", "", 200, `{"mode":"single","local":true,"registration":false}`}

func sessionSteps(token string, requests ...exchange) []exchange {
	login := exchange{"POST", "/api/v1/auth/local", "", `{"cli":true}`, 200,
		fmt.Sprintf(`{"token":%q,"expires_at":%d}`, token, time.Now().Unix()+300)}
	steps := append([]exchange{configStep, login}, requests...)
	return append(steps, exchange{"POST", "/api/v1/auth/logout", token, `{}`, 200, `{}`})
}

func TestLocalSession(t *testing.T) {
	steps := sessionSteps("local-one",
		exchange{"GET", root, "local-one", "", 200, listing},
		exchange{"GET", root + "/雨 天/branches/出门/context", "local-one", "", 200, reply})
	steps[len(steps)-1].status = 503 // cleanup must not change the result
	steps = append(steps, sessionSteps("local-two", exchange{"GET", root, "local-two", "", 401, `{"detail":"local-two"}`})...)
	steps = append(steps, sessionSteps("local-three", exchange{"GET", "/api/v1/me", "local-three", "", 200, meReply("session")})...)
	serveSteps(t, steps...)
	invoke(t, "", reply, "--json", "context")
	if msg := failure(t, "", "list"); !strings.Contains(msg, "401") || strings.Contains(msg, "local-two") {
		t.Fatal(msg)
	}
	invoke(t, "", meReply("session"), "--json", "me")
}

func TestNoLocalFallback(t *testing.T) {
	for _, key := range []string{"STORY_TOKEN", "STORY_AUTHOR_TOKEN", "STORY_MANAGE_TOKEN", "STORY_ADMIN_TOKEN"} {
		t.Run(key, func(t *testing.T) {
			serveSteps(t)
			t.Setenv(key, "")
			if msg := failure(t, "", "list"); !strings.Contains(msg, key) {
				t.Fatal(msg)
			}
		})
	}
	for _, config := range []string{`{"mode":"multi","local":true}`, `{"mode":"single","local":false}`, `{}`} {
		t.Run(config, func(t *testing.T) {
			step := configStep
			step.reply = config
			serveSteps(t, step)
			failure(t, "", "list")
		})
	}
	for _, tc := range []struct {
		status int
		reply  string
		logout bool
	}{
		{403, `{}`, false}, {200, `{}`, false}, {200, `{"token":"bad token"}`, false},
		{200, `{"token":"local-secret","expires_at":1}`, true}, {200, `{"token":"local-secret","expires_at":4102444800}`, true},
	} {
		t.Run(tc.reply, func(t *testing.T) {
			steps := sessionSteps("local-secret")
			steps[1].status, steps[1].reply = tc.status, tc.reply
			if !tc.logout {
				steps = steps[:2]
			}
			serveSteps(t, steps...)
			failure(t, "", "list")
		})
	}
}

func TestPersonalCredentialSelection(t *testing.T) {
	game := exchange{"GET", "/api/v1/me", "game-secret", "", 200, meReply("game")}
	manage := exchange{"GET", "/api/v1/me", "manage-secret", "", 200, meReply("manage")}
	author := exchange{"GET", "/api/v1/me", "author-secret", "", 200, meReply("author")}
	serveSteps(t, author, exchange{"GET", authorURL + "history", "author-secret", "", 200, receipt},
		game, manage, author, exchange{"GET", authorURL + "history", "game-secret", "", 200, receipt},
		game, manage, author)
	t.Setenv("STORY_AUTHOR_TOKEN", "author-secret")
	failure(t, "", "author", "history")
	failure(t, draftJSON, "--save", "雨 天", "author", "preview")
	failure(t, "", "list")
	failure(t, "", "tokens", "list")
	t.Setenv("STORY_SAVE", "雨 天")
	t.Setenv("STORY_BRANCH", "出门")
	invoke(t, "", "核对结果\n", "author", "history")
	t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
	failure(t, "", "context")
	t.Setenv("STORY_TOKEN", "game-secret")
	invoke(t, "", "核对结果\n", "author", "history")
	invoke(t, "", meReply("game"), "--json", "me")
	t.Setenv("STORY_ADMIN_TOKEN", "old-secret")
	if msg := failure(t, "", "list"); !strings.Contains(msg, "STORY_ADMIN_TOKEN") || strings.Contains(msg, "old-secret") {
		t.Fatal(msg)
	}
	invoke(t, "", "正文篇幅：自动\n", "length")
}

func TestRejectInvalidIdentity(t *testing.T) {
	for key, value := range map[string]any{
		"deployment_id": "other", "user_id": "other", "credential_kind": "session", "credential_id": "", "role": nil, "expires_at": 1,
	} {
		t.Run(key, func(t *testing.T) {
			var fields map[string]any
			json.Unmarshal([]byte(meReply("author")), &fields)
			fields[key] = value
			bad, _ := json.Marshal(fields)
			serveSteps(t, exchange{"GET", "/api/v1/me", "game-secret", "", 200, meReply("game")},
				exchange{"GET", "/api/v1/me", "author-secret", "", 200, string(bad)})
			t.Setenv("STORY_TOKEN", "game-secret")
			t.Setenv("STORY_AUTHOR_TOKEN", "author-secret")
			failure(t, "", "list")
		})
	}
	t.Run("unauthorized", func(t *testing.T) {
		serveSteps(t, exchange{"GET", "/api/v1/me", "game-secret", "", 401, `{"detail":"game-secret author-secret"}`})
		t.Setenv("STORY_TOKEN", "game-secret")
		t.Setenv("STORY_AUTHOR_TOKEN", "author-secret")
		if msg := failure(t, "", "list"); !strings.Contains(msg, "401") || strings.Contains(msg, "secret") {
			t.Fatal(msg)
		}
	})
}

func TestTokens(t *testing.T) {
	const path = "/api/v1/me/tokens"
	const issued = `{"id":"abc","token":"issued-secret"}`
	expires := strconv.FormatInt(time.Now().Unix()+3600, 10)
	steps := sessionSteps("local-list", exchange{"GET", path, "local-list", "", 200, `{"items":[]}`})
	steps = append(steps, sessionSteps("local-issue", exchange{"POST", path, "local-issue",
		`{"confirm":true,"expires_at":` + expires + `,"kind":"game","label":"agent"}`, 200, issued})...)
	steps = append(steps, sessionSteps("local-delete", exchange{"DELETE", path + "/abc", "local-delete", "", 200, `{"revoked":true}`})...)
	serveSteps(t, steps...)
	failure(t, "", "tokens", "create", "game", "--label", "agent", "--expires-at", expires)
	failure(t, "", "tokens", "create", "session", "--label", "agent", "--expires-at", expires, "--confirm")
	failure(t, "", "tokens", "create", "manage", "--label", "agent", "--expires-at", "1", "--confirm")
	failure(t, "", "tokens", "revoke", "../bad")
	invoke(t, "", "{\n  \"items\": []\n}\n", "tokens", "list")
	invoke(t, "", issued, "--json", "tokens", "create", "game", "--label", "agent", "--expires-at", expires, "--confirm")
	invoke(t, "", `{"revoked":true}`, "--json", "tokens", "revoke", "abc")
}
