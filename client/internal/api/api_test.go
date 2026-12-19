package api

import (
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"mw/internal/gen"
)

func config(t *testing.T) *Credentials {
	t.Helper()
	for purpose, name := range Env {
		t.Setenv(name, "opaque-"+purpose+"-proof")
	}
	c, e := FromEnv()
	if e != nil {
		t.Fatal(e)
	}
	return c
}
func TestBaseAndRedirect(t *testing.T) {
	c := config(t)
	for _, base := range []string{"http://example.net", "file:///tmp", "http://localhost:0", "http://localhost:99999", "https://user:pass@example.org", "https://example.org?x", "http://[::1]#fragment"} {
		if _, e := New(base, c); e == nil {
			t.Fatalf("accepted %s", base)
		}
	}
	for _, base := range []string{"https://example.net", "http://localhost:8766", "http://[::1]", "http://127.0.0.1"} {
		if _, e := New(base, c); e != nil {
			t.Fatal(e)
		}
	}
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != gen.MePath || r.Header.Get("Authorization") != "Bearer "+c.Tokens["game"] {
			t.Error("unexpected request or wrong credential")
		}
		http.Redirect(w, r, gen.WorkspacesPath, 307)
	}))
	defer s.Close()
	client, _ := New(s.URL, c)
	if _, e := client.Do("game", "GET", gen.MePath, nil); e == nil {
		t.Fatal("followed redirect")
	}
}
func TestSecrets(t *testing.T) {
	t.Setenv("MW_AUX_TOKEN", "extra<&>-value")
	c := config(t)
	raw := map[string]any{"nested": []any{map[string]any{"approval": "approval-123", "selection": "sel-123", "delete_token": "del-123", "n": json.Number("9007199254740993")}}, "ok": true}
	c.Latch(raw)
	b, _ := json.Marshal(Public(raw))
	if string(b) != `{"nested":[{"n":9007199254740993}],"ok":true}` || c.RedactSecrets(b) != nil {
		t.Fatal("unexpected projection")
	}
	original, _ := json.Marshal(raw)
	if !strings.Contains(string(original), "sel-123") {
		t.Fatal("lost proof")
	}
	for _, s := range []string{"approval-123", "del-123", "sel-123", "extra<&>-value", `extra\u003c\u0026\u003e-value`, c.Tokens["game"], c.Tokens["author"], c.Tokens["collab"], c.Tokens["manage"]} {
		if c.RedactSecrets([]byte("prefix"+s+"suffix")) == nil {
			t.Fatal("leak")
		}
	}
	if c.CheckSession([]byte(c.Tokens["author"])) == nil {
		t.Fatal("persisted a token")
	}
	t.Setenv("MW_AUTHOR_TOKEN", c.Tokens["game"])
	if _, e := FromEnv(); e == nil {
		t.Fatal("accepted shared token")
	}
}
func TestFailureAndRequestFiltering(t *testing.T) {
	c := config(t)
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" {
			t.Error("unsafe request escaped")
		}
		w.WriteHeader(422)
		_, _ = w.Write([]byte(`{"error":{"code":"GUARD_REJECTED","written":false,"detail":"denied","context":{"hint":"check input"}}}`))
	}))
	defer s.Close()
	client, _ := New(s.URL, c)
	for _, body := range []map[string]any{{"args": map[string]any{"token": "bad"}}, {"x": c.Tokens["collab"]}} {
		if _, e := client.Do("game", "POST", gen.WorkspacesIdApplyPath, body); e == nil {
			t.Fatal("accepted secret")
		}
	}
	_, err := client.Do("game", "GET", gen.MePath, nil)
	var f *Failure
	if !errors.As(err, &f) || !strings.Contains(err.Error(), "当前规则限制") || !strings.Contains(err.Error(), "check input") || *f.ErrorEnvelope.Error.Written {
		t.Fatal(err)
	}
}
