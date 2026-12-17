package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"
)

const (
	root    = "/api/v1/saves"
	listing = `{"active_slot":"雨 天","saves":[{"name":"旧档","active":false,"archived":true,"error":"格式不支持"},
	{"name":"雨 天","active":true,"story_id":"old-town","active_branch":"出门","head_node":4,"step":3,"time_label":"第1天","error":null}]}`
	reply = `{"text":"已完成\n","version":"v2","node":0,"step":0,"branch":"main","save":"雨 天"}`
)

func serve(t *testing.T, h http.HandlerFunc) string {
	t.Helper()
	base := serveRaw(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/api/v1/me" {
			kind := map[string]string{
				"Bearer game-secret": "game", "Bearer test-secret": "game",
				"Bearer creator-secret": "author", "Bearer author-secret": "author",
				"Bearer manage-secret": "manage",
			}[r.Header.Get("Authorization")]
			if r.Method != "GET" || kind == "" {
				t.Error("invalid /me request")
			}
			io.WriteString(w, meReply(kind))
			return
		}
		h(w, r)
	})
	t.Setenv("STORY_TOKEN", "game-secret")
	return base
}

func unsetEnv(t *testing.T, name string) {
	t.Helper()
	t.Setenv(name, "") // Restore the original environment at cleanup, including an unset variable.
	if err := os.Unsetenv(name); err != nil {
		t.Fatal(err)
	}
}

func serveRaw(t *testing.T, h http.HandlerFunc) string {
	t.Helper()
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	t.Setenv("STORY_URL", srv.URL+"/")
	for _, key := range []string{"STORY_TOKEN", "STORY_AUTHOR_TOKEN", "STORY_MANAGE_TOKEN", "STORY_ADMIN_TOKEN", "STORY_COLLAB_TOKEN", "STORY_WORKSPACE"} {
		unsetEnv(t, key)
	}
	t.Setenv("STORY_SAVE", "")
	t.Setenv("STORY_BRANCH", "")
	// os.UserConfigDir uses different environment variables on Windows, macOS and Unix.
	dir := filepath.Join(t.TempDir(), "用户 配置")
	for _, key := range []string{"APPDATA", "USERPROFILE", "HOME", "XDG_CONFIG_HOME"} {
		t.Setenv(key, dir)
	}
	config, err := os.UserConfigDir()
	if err != nil {
		t.Fatal(err)
	}
	if rel, err := filepath.Rel(dir, config); err != nil || !filepath.IsLocal(rel) {
		t.Fatalf("config directory %q outside test directory %q", config, dir)
	}
	return srv.URL
}

func invoke(t *testing.T, input, want string, args ...string) {
	t.Helper()
	var out strings.Builder
	if err := run(args, strings.NewReader(input), &out); err != nil || out.String() != want {
		t.Fatalf("%v: output=%q, err=%v; want %q", args, out.String(), err, want)
	}
}

func failure(t *testing.T, input string, args ...string) string {
	t.Helper()
	var out strings.Builder
	err := run(args, strings.NewReader(input), &out)
	if err == nil || out.Len() != 0 {
		t.Fatalf("%v: expected failure with empty stdout, got err=%v output=%q", args, err, out.String())
	}
	return err.Error()
}

func TestList(t *testing.T) {
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != "GET" || r.RequestURI != root || r.Header.Get("Authorization") != "Bearer game-secret" {
			t.Errorf("unexpected list request: %s %s", r.Method, r.RequestURI)
		}
		io.WriteString(w, listing)
	})
	invoke(t, "", "  旧档 错误: \"格式不支持\" [已归档]\n* 雨 天 old-town 出门 #4 步 3 第1天\n", "list")
	invoke(t, "", listing, "--json", "list")
}

func TestContextSelection(t *testing.T) {
	for _, tc := range []struct {
		name, save, branch, want string
		flags                    []string
		calls                    int32
	}{
		{"current", "", "", "雨 天/branches/出门", nil, 2},
		{"current override", "", "支线", "雨 天/branches/支线", nil, 2},
		{"explicit", "雨 天", "", "雨 天/branches/main", nil, 1},
		{"flags", "环境", "支线", "雨 天/branches/另一条线", []string{"--save", "雨 天", "--branch", "另一条线"}, 1},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var calls atomic.Int32
			base := serve(t, func(w http.ResponseWriter, r *http.Request) {
				n := calls.Add(1)
				if r.Method != "GET" || r.Header.Get("Authorization") != "Bearer test-secret" {
					t.Error("expected authenticated GET")
				}
				if tc.calls == 2 && n == 1 {
					if r.RequestURI != root {
						t.Error(r.RequestURI)
					}
					io.WriteString(w, listing)
					return
				}
				if r.URL.Path != root+"/"+tc.want+"/context" || !strings.Contains(r.RequestURI, "%20") ||
					r.URL.Query().Get("keywords") != "茶 &?+#" || r.URL.Query().Get("regenerate") != "true" {
					t.Error(r.RequestURI)
				}
				io.WriteString(w, reply)
			})
			t.Setenv("STORY_SAVE", tc.save)
			t.Setenv("STORY_BRANCH", tc.branch)
			t.Setenv("STORY_TOKEN", "test-secret")
			t.Setenv("STORY_URL", "http://invalid.example")
			args := append(tc.flags, "--url", base, "--json", "context", "茶 &?+#", "--regenerate")
			invoke(t, "", reply, args...)
			if calls.Load() != tc.calls {
				t.Errorf("calls=%d", calls.Load())
			}
		})
	}
}

func TestLengthPreference(t *testing.T) {
	const data = `{"text":"版本行\n增量\n","version":"v2","node":1,"step":1,"branch":"main","save":"a"}`
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != root+"/a/branches/main/context" || r.URL.Query().Has("length") {
			t.Errorf("unexpected request: %s", r.RequestURI)
		}
		io.WriteString(w, data)
	})
	t.Setenv("STORY_SAVE", "a")
	const long = "版本行\n【正文篇幅】长篇 1000-1500 字，不含状态栏；只展开当前互动，不代玩家行动。\n增量\n"
	invoke(t, "", "正文篇幅：自动\n", "length")
	invoke(t, "", "正文篇幅：长篇 1000-1500 字\n", "length", "long")
	invoke(t, "", long, "context", "--since", "cursor")
	invoke(t, "", strings.Replace(long, "长篇 1000-1500", "约 300", 1), "--length", "300", "context")
	invoke(t, "", long, "context", "--regenerate")
	invoke(t, "", data, "--json", "context")
	invoke(t, "", "正文篇幅：800-1200 字\n", "length", "800-1200")
	for _, bad := range []string{"1200-800", "0", "-1", "free text", "1-2-3"} {
		failure(t, "", "length", bad)
	}
	invoke(t, "", "正文篇幅：800-1200 字\n", "length")
	failure(t, "", "--length", "long", "commit", "v2")
	invoke(t, "", "正文篇幅：自动\n", "length", "auto")
	invoke(t, "", "版本行\n增量\n", "context")
}

func TestNewSaveLength(t *testing.T) {
	const data = `{"text":"版本行\n上下文\n【正文篇幅】默认中篇 500-800 字\n增量\n","narration_hint":"【正文篇幅】默认中篇 500-800 字","version":"v2","node":1,"step":1,"branch":"main","save":"a"}`
	serve(t, func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, data) })
	t.Setenv("STORY_SAVE", "a")
	const medium = "版本行\n上下文\n【正文篇幅】默认中篇 500-800 字\n增量\n"
	invoke(t, "", "正文篇幅：长篇 1000-1500 字\n", "length", "long")
	invoke(t, "", medium, "context")
	invoke(t, "", "版本行\n【正文篇幅】短篇 200-400 字，不含状态栏；只展开当前互动，不代玩家行动。\n上下文\n增量\n", "--length", "short", "context")
	invoke(t, "", "版本行\n上下文\n增量\n", "--length", "auto", "context")
	invoke(t, "", medium, "context", "--since", "cursor")
	invoke(t, "", data, "--json", "context")
	invoke(t, "", "正文篇幅：长篇 1000-1500 字\n", "length")
}

func TestContextOptions(t *testing.T) {
	const cursor = "-X+%&?#/= 飞:01"
	for _, tc := range []struct {
		args []string
		want url.Values
	}{
		{nil, url.Values{"keywords": {""}}},
		{[]string{"--mode", "full"}, url.Values{"keywords": {""}, "mode": {"full"}}},
		{[]string{"买茶", "--mode=turn"}, url.Values{"keywords": {"买茶"}, "mode": {"turn"}}},
		{[]string{"--since", cursor}, url.Values{"keywords": {""}, "since": {cursor}}},
		{[]string{"买 茶", "--regenerate", "--since=" + cursor, "--mode", "delta"},
			url.Values{"keywords": {"买 茶"}, "since": {cursor}, "mode": {"delta"}, "regenerate": {"true"}}},
	} {
		t.Run(strings.Join(tc.args, " "), func(t *testing.T) {
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				if r.Method != "GET" || r.URL.Path != root+"/a/branches/main/context" || !reflect.DeepEqual(r.URL.Query(), tc.want) {
					t.Errorf("unexpected context request: %s %s", r.Method, r.RequestURI)
				}
				io.WriteString(w, reply)
			})
			invoke(t, "", "已完成\n", append([]string{"--save", "a", "context"}, tc.args...)...)
		})
	}
}

func TestNoCurrentFallback(t *testing.T) {
	for _, body := range []string{
		`{"active_slot":null,"saves":[{"name":"A","active_branch":"main"}]}`,
		`{"active_slot":"B","saves":[{"name":"A","active_branch":"main"}]}`,
		`{"active_slot":"A","saves":[{"name":"A"}]}`,
		`{"active_slot":"A","saves":[{"name":"A","error":"bad","active_branch":"main"}]}`,
		`{"active_slot":"A","saves":[{"name":"A","active":false,"active_branch":"main"}]}`,
		`{}`,
	} {
		var calls atomic.Int32
		serve(t, func(w http.ResponseWriter, r *http.Request) {
			calls.Add(1)
			io.WriteString(w, body)
		})
		failure(t, `{}`, "commit", "v1")
		if calls.Load() != 1 {
			t.Errorf("unexpected fallback for %s", body)
		}
	}
}

func TestCommit(t *testing.T) {
	const turn = `{"input":"买茶","big":9007199254740993}`
	file := filepath.Join(t.TempDir(), "回合 草稿.json")
	if err := os.WriteFile(file, []byte("\uFEFF\r\n"+turn+"\r\n"), 0600); err != nil {
		t.Fatal(err)
	}
	var calls atomic.Int32
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		n := calls.Add(1)
		if r.Method != "POST" || r.URL.Path != root+"/档/branches/main/turns" || r.Header.Get("Content-Type") != "application/json" {
			t.Errorf("unexpected commit: %s %s", r.Method, r.RequestURI)
		}
		var got map[string]json.RawMessage
		if err := json.NewDecoder(r.Body).Decode(&got); err != nil {
			t.Error(err)
		}
		if string(got["turn"]) != turn || string(got["version"]) != `"v1"` || string(got["request_id"]) != `"my-id"` {
			t.Errorf("bad commit: %s", got)
		}
		if n == 1 && len(got) != 3 || n == 2 && string(got["regenerate"]) != `"改写"` {
			t.Error("regenerate mismatch")
		}
		io.WriteString(w, reply)
	})
	t.Setenv("STORY_SAVE", "档")
	invoke(t, "\n"+turn, "已完成\n", "--request-id", "my-id", "commit", "v1", "-")
	invoke(t, "", "已完成\n", "--request-id", "my-id", "commit", "v1", file, "--regenerate", "改写")
}

func TestQuery(t *testing.T) {
	for _, argv := range [][]string{
		{"scene", "--as", "anna"}, {"map"}, {"cast"}, {"show", "--json"}, {"panel"}, {"player"},
		{"graph", "memories", "preview"}, {"graph", "preview"}, {"graph", "--node", "0", "preview"},
		{"graph", "--tag", "preview", "parts", "character:anna"},
		{"graph", "--step=1", "outcomes", "--ref", "character:anna", "--role", "actor", "--limit", "5"},
		{"graph", "--node", "7", "outcomes", "--ref", "node:dial", "--generation", "2", "--role", "part"},
		{"graph", "outcomes", "--type", "demo.Test", "--id", "preview"},
		{"graph", "preview", "--brief", "--director", "--regenerate"},
		{"types", "list"}, {"types", "--step", "0", "describe", "std.Percentage"},
		{"types", "--node=1", "dependencies", "std.Percentage"}, {"types", "usages", "std.Percentage"},
		{"views", "list"}, {"views", "--step", "0", "list"}, {"views", "--node=1", "list"},
		{"history", "--limit", "3"}, {"branches"}, {"tree"}, {"diff", "7", "8"},
	} {
		t.Run(strings.Join(argv, " "), func(t *testing.T) {
			preview := argv[0] == "graph" && (argv[1] == "preview" || argv[1] == "--node" && argv[3] == "preview")
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				var body struct {
					Command string
					Args    []string
					Draft   json.RawMessage
				}
				if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
					t.Error(err)
				}
				if r.Method != "POST" || r.URL.Path != root+"/a/branches/main/query" || body.Command != argv[0] || !reflect.DeepEqual(body.Args, argv[1:]) {
					t.Errorf("bad query: %s %+v", r.RequestURI, body)
				}
				if preview && string(body.Draft) != `{"minutes":3}` || !preview && body.Draft != nil {
					t.Error("wrong draft")
				}
				io.WriteString(w, `{"text":"查询"}`)
			})
			t.Setenv("STORY_SAVE", "a")
			input := ""
			if preview {
				input = `{"minutes":3}`
			}
			invoke(t, input, "查询\n", argv...)
		})
	}
}

func TestQuerySlot(t *testing.T) {
	for _, cmd := range []string{"types", "views"} {
		t.Run(cmd, func(t *testing.T) {
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				var body map[string]any
				want := map[string]any{"command": cmd, "args": []any{"--tag", "起点", "list"}}
				if err := json.NewDecoder(r.Body).Decode(&body); err != nil || !reflect.DeepEqual(body, want) ||
					r.Method != "POST" || r.URL.Path != root+"/雨 天/branches/出门/query" {
					t.Errorf("bad %s query: %s %+v", cmd, r.RequestURI, body)
				}
				io.WriteString(w, `{"text":"{\"digest\":\"abc\",\"entries\":{}}\n"}`)
			})
			t.Setenv("STORY_SAVE", "旧档")
			t.Setenv("STORY_BRANCH", "出门")
			for _, args := range [][]string{{cmd, "--slot", "雨 天"}, {cmd, "--slot=雨 天"}} {
				invoke(t, "", "{\"digest\":\"abc\",\"entries\":{}}\n", append(args, "--tag", "起点", "list")...)
			}
			failure(t, "", cmd, "--slot", "--step", "0", "list")
			failure(t, "", "--save", "旧档", cmd, "--slot", "雨 天", "list")
		})
	}
}

func TestPreviewFile(t *testing.T) {
	const turn = `{"narration":"门铃响了。","big":9007199254740993}`
	file := filepath.Join(t.TempDir(), "同一 草稿=1.json")
	if err := os.WriteFile(file, []byte(turn), 0600); err != nil {
		t.Fatal(err)
	}
	args := []string{"--tag=起点", "preview", "--director", "--brief", "--regenerate"}
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		var body struct {
			Command string
			Args    []string
			Draft   json.RawMessage
		}
		dec := json.NewDecoder(r.Body)
		dec.DisallowUnknownFields()
		if err := dec.Decode(&body); err != nil {
			t.Error(err)
		}
		if r.Method != "POST" || r.RequestURI != root+"/a/branches/main/query" || body.Command != "graph" ||
			!reflect.DeepEqual(body.Args, args) || string(body.Draft) != turn {
			t.Errorf("bad file preview: %s %+v", r.RequestURI, body)
		}
		io.WriteString(w, `{"text":"预演"}`)
	})
	t.Setenv("STORY_SAVE", "a")
	invoke(t, "not stdin", "预演\n", "graph", "--tag=起点", "preview", "--director", "--file", file, "--brief", "--regenerate")
	invoke(t, "", "预演\n", append(append([]string{"graph"}, args...), "--file="+file)...)
	invoke(t, "\uFEFF"+turn+"\r\n", "预演\n", append(append([]string{"graph"}, args...), "--file", "-")...)
}

func TestFacetContextAndAdvance(t *testing.T) {
	const context = `{"text":"demo.Dream 5\n","evolution":{"facet":"sleeper","clocks":{"demo.Dream":5}},"version":"v1","node":1,"step":1,"branch":"main","save":"demo"}`
	const turn = `{"input":"wait","narration":"bell","advance":{"clock":"demo.Dream","ticks":9007199254740991}}`
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/context") {
			io.WriteString(w, context)
			return
		}
		key := "turn"
		if strings.HasSuffix(r.URL.Path, "/query") {
			key = "draft"
		}
		var got map[string]json.RawMessage
		if err := json.NewDecoder(r.Body).Decode(&got); err != nil || string(got[key]) != turn {
			t.Errorf("unexpected %s: %s, %v", key, got, err)
		}
		io.WriteString(w, reply)
	})
	t.Setenv("STORY_SAVE", "demo")
	invoke(t, "", context, "--json", "context")
	invoke(t, "", "demo.Dream 5\n", "context")
	invoke(t, turn, reply, "--json", "graph", "preview", "--brief")
	invoke(t, turn, "已完成\n", "commit", "v1")
}

func TestRender(t *testing.T) {
	const (
		header   = "雨 天 v2 main #0 步 0\n"
		bar      = "---\n\n**当前状态**\n* **时间**： 第1天\n"
		warning  = "interrupted 15 电话响起。\n"
		director = "【导演结算】 {\"deferred\":[1]}\n"
		turn     = `{"input":"等一会儿","narration":"第一段。\n第二段。\n","minutes":5}`
		view     = "服务端正文。\n\n" + bar
	)
	file := filepath.Join(t.TempDir(), "回合.json")
	if err := os.WriteFile(file, []byte(turn), 0600); err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct{ name, receipt, rendered string }{
		{"normal", header + view, view},
		{"director", header + director + view, director + view},
		{"interrupted", header + warning + director + bar, warning + director + bar},
		{"ignore text", header + bar, "自定义视图\n\n"},
		{"empty view", header + bar, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			fields := map[string]any{
				"version": "v2", "node": 0, "step": 0, "branch": "main", "save": "雨 天",
				"text": tc.receipt, "rendered": tc.rendered,
			}
			response, err := json.Marshal(fields)
			if err != nil {
				t.Fatal(err)
			}
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				var got map[string]json.RawMessage
				if err := json.NewDecoder(r.Body).Decode(&got); err != nil || len(got) != 3 || string(got["turn"]) != turn {
					t.Errorf("unexpected commit: %s, %v", got, err)
				}
				w.Write(response)
			})
			t.Setenv("STORY_SAVE", "雨 天")
			invoke(t, turn, tc.rendered, "--render", "commit", "v1")
			if tc.name == "normal" {
				invoke(t, "", tc.rendered, "--render", "commit", "v1", file)
				invoke(t, turn, tc.receipt, "commit", "v1")
				invoke(t, turn, string(response), "--json", "commit", "v1")
			}
		})
	}
}

func TestRenderRequiresString(t *testing.T) {
	for _, extra := range []string{"", `,"rendered":null`, `,"rendered":{}`, `,"view":{"rendered":"嵌套字段"}`} {
		t.Run("response"+extra, func(t *testing.T) {
			var calls atomic.Int32
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				io.WriteString(w, strings.TrimSuffix(reply, "}")+extra+"}")
			})
			msg := failure(t, `{"narration":"草稿"}`, "--save", "a", "--request-id", "my-id", "--render", "commit", "v1")
			if calls.Load() != 1 || !strings.Contains(msg, "rendered") || !strings.Contains(msg, "已提交") ||
				!strings.Contains(msg, "勿重试") || !strings.Contains(msg, "my-id") || strings.Contains(msg, "草稿") {
				t.Errorf("calls=%d, error=%q", calls.Load(), msg)
			}
		})
	}
}

func TestCommitFailure(t *testing.T) {
	for _, code := range []int{307, 409, 503, 200} {
		t.Run(fmt.Sprint(code), func(t *testing.T) {
			ids := make(chan string, 2)
			var calls atomic.Int32
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				if calls.Add(1) > 2 {
					w.WriteHeader(500)
					return
				}
				var body struct {
					ID string `json:"request_id"`
				}
				json.NewDecoder(r.Body).Decode(&body)
				ids <- body.ID
				w.Header().Set("Location", "/redirected")
				w.WriteHeader(code)
				io.WriteString(w, `{"detail":"冲突 Bearer test-secret"}`)
			})
			t.Setenv("STORY_TOKEN", "test-secret")
			t.Setenv("STORY_SAVE", "A")
			var prev string
			for i, args := range [][]string{{"commit", "v"}, {"--render", "commit", "v"}} {
				msg := failure(t, `{"narration":"不应输出"}`, args...)
				if calls.Load() != int32(i+1) {
					t.Fatal("missing request, retry or redirect")
				}
				id := <-ids
				if id == "" || id == prev || !strings.Contains(msg, id) || strings.Contains(msg, "test-secret") ||
					(code != 200 && (!strings.Contains(msg, fmt.Sprint(code)) || !strings.Contains(msg, "冲突"))) {
					t.Errorf("bad error for id %q: %s", id, msg)
				}
				prev = id
			}
		})
	}
}

func TestBadResponses(t *testing.T) {
	for _, body := range []string{`{`, `null`, `{} {}`, `{"text":null}`, `{"text":1}`, `{"text":"without metadata"}`,
		`{"text":"Bearer test-secret","version":"v","node":0,"step":0,"branch":"main","save":"a"}`} {
		serve(t, func(w http.ResponseWriter, r *http.Request) {
			if r.URL.RawQuery != "keywords=" {
				t.Errorf("unexpected context query: %s", r.URL.RawQuery)
			}
			io.WriteString(w, body)
		})
		t.Setenv("STORY_SAVE", "a")
		t.Setenv("STORY_TOKEN", "test-secret")
		for _, args := range [][]string{{"context"}, {"--json", "context"}} {
			if msg := failure(t, "", args...); strings.Contains(msg, "test-secret") {
				t.Fatal("credentials leaked in diagnostic")
			}
		}
	}
}

func TestInvalidInputNeverSent(t *testing.T) {
	serveRaw(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected HTTP request") })
	badFile := filepath.Join(t.TempDir(), "bad.json")
	if err := os.WriteFile(badFile, []byte(`[]`), 0600); err != nil {
		t.Fatal(err)
	}
	for _, args := range [][]string{
		{"context", "--mode"}, {"context", "--mode", "other"}, {"context", "--since="},
		{"context", "--since", "--regenerate"}, {"context", "--mode", "turn", "--mode", "full"},
		{"context", "--since", "a", "--since=b"}, {"context", "--regenerate", "--regenerate"},
		{"context", "--unknown"}, {"context", "a", "b"}, {"graph", "preview", "--file"},
		{"graph", "preview", "--file", "--brief"}, {"graph", "preview", "--file", "-", "--file=-"},
		{"graph", "preview", "--file", badFile}, {"graph", "preview", "--file", badFile + ".missing"},
		{"--render", "list"}, {"--render", "context"}, {"--render", "--json", "commit", "v"},
	} {
		failure(t, "{}", args...)
	}
	for _, input := range []string{"", `[]`, `null`, `"x"`, `{`, `{} {}`, "{\"bad\":\"\xff\"}",
		"\uFEFF\uFEFF{}", "\uFEFF{} {}", "\xff\xfe{\x00}\x00"} {
		failure(t, input, "commit", "v1")
		failure(t, input, "graph", "preview")
	}
	failure(t, "{}", "commit", "v1", "--regenerate")
	failure(t, "", "--save", "..", "context")
	failure(t, "", "switch", "A")
	failure(t, "", "--branch=", "cast")
	t.Setenv("STORY_TOKEN", "secret\ninvalid")
	failure(t, "", "list")
}

func TestAddressPolicy(t *testing.T) {
	for _, base := range []string{"http://localhost:8765", "http://127.0.0.1", "http://[::1]", "https://example.org/path/"} {
		if _, err := newAPI(base); err != nil {
			t.Errorf("%s: %v", base, err)
		}
	}
	for _, base := range []string{"file:///tmp", "http://", "http://example.org", "http://127.0.0.1.example.org",
		"http://192.168.1.2", "http://[::]", "http://localhost@evil", "https://user:secret@host", "https://host?secret", "http://localhost:65536", "https://host#secret"} {
		if _, err := newAPI(base); err == nil || strings.Contains(err.Error(), "secret") {
			t.Errorf("%s: %v", base, err)
		}
	}
}
