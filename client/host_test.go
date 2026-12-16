package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net/http"
	"strings"
	"testing"
)

func TestHostInputBeforeNetwork(t *testing.T) {
	serveRaw(t, func(http.ResponseWriter, *http.Request) { t.Error("mismatch must not reach server") })
	t.Setenv("STORY_TOKEN", "game-secret")
	t.Setenv("STORY_INPUT_SHA256", fmt.Sprintf("%x", sha256.Sum256([]byte(" 你说。\n正文约 60 字。"))))
	for _, draft := range []string{`{}`, `{"input":"你说。"}`, `{"input":null}`, `{"input":" 你说。\n正文约 60 字。","protocol":"building/1","draft":{}}`} {
		var out strings.Builder
		err := runHosted([]string{"--guide", "--save", "a", "commit", version}, strings.NewReader(draft), &out)
		if err == nil || !strings.Contains(err.Error(), localInput) || out.Len() != 0 {
			t.Fatal(err, out.String())
		}
	}
	for _, draft := range []string{`{"input":" 你说。\n正文约 60 字。"}`, `{"protocol":"building/1","draft":{"input":" 你说。\n正文约 60 字。"}}`} {
		if err := checkHostInput(commitRequest{Turn: json.RawMessage(draft)}); err != nil {
			t.Fatal(err)
		}
	}
	if err := checkHostInput(commitRequest{Regenerate: "side"}); err != nil {
		t.Fatal(err)
	}
}

func TestHostProtocol(t *testing.T) {
	t.Setenv("STORY_INPUT_SHA256", "")
	const view = "  原文\r\n【玩家视图】\n保留空格  \n"
	for _, tc := range []struct {
		name, op string
		args     []string
	}{
		{"commit", "commit", []string{"--guide", "commit", version}},
		{"render", "commit", []string{"--render", "commit", version}},
		{"verify", "verify", []string{"--guide", "--request-id", "lost-1", "verify", version}},
		{"context", "context", []string{"--json", "context"}},
		{"regenerate", "", []string{"--guide", "context", "--regenerate"}},
		{"spoof", "", []string{"--guide", "graph", "preview", "--brief"}},
		{"wrong_target", "", []string{"--guide", "commit", version}},
		{"secret", "", []string{"--json", "commit", version}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				data := map[string]any{"text": view, "rendered": view, "mode": "full", "save": "a",
					"branch": "main", "node": 1, "step": 1, "version": version}
				if tc.name == "wrong_target" {
					data["branch"] = "side"
				}
				if tc.name == "secret" {
					data["rendered"] = "game-secret"
				}
				json.NewEncoder(w).Encode(data)
			})
			var out strings.Builder
			args := append([]string{"--save", "a", "--branch", "main"}, tc.args...)
			err := runHosted(args, strings.NewReader(`{}`), &out)
			if tc.name == "wrong_target" || tc.name == "secret" {
				if err == nil || out.Len() != 0 {
					t.Fatal("unsafe host output")
				}
				return
			}
			var packet struct {
				Format, Text string
				Event        *hostEvent
			}
			if err != nil || json.Unmarshal([]byte(out.String()), &packet) != nil || packet.Format != "story-host/1" || packet.Text == "" {
				t.Fatal(err, out.String())
			}
			e := packet.Event
			if tc.op == "" {
				if e != nil {
					t.Fatal(e)
				}
			} else if e == nil || e.Op != tc.op || e.Save != "a" || e.Branch != "main" || e.Version != version {
				t.Fatal(out.String())
			} else if tc.op == "context" {
				if e.Mode != "full" || e.Rendered != nil {
					t.Fatal(e)
				}
			} else if e.Rendered == nil || *e.Rendered != view {
				t.Fatal("changed player view")
			}
		})
	}
}
