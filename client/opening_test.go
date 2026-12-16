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
	openingRev     = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	localSource    = `"revision":"` + openingRev + `"`
	lockedSource   = `"profile_id":"组合 A","lock_id":"` + openingRev + `"`
	storyCatalog   = `{` + localSource + `,"items":[{"id":"old-town","name":"小镇","world":"town","default_start":"雨天","validation":{"valid":true},"data":{"starts":{"雨天":{},"晴天":{}},"creation":{"hidden":"私密资料"}}}]}`
	openingForm    = `{` + localSource + `,"player":"shared.test","templates":["shared.test"],"questions":[{"id":"a","question":"年龄"},{"id":"b","question":"喜欢什么","detail":"默认：无"},{"id":"c","question":"已知问题"}],"controls":{"a":{"required":true,"encoding":"integer"},"b":{"required":false,"encoding":"string"},"c":{"required":false,"encoding":"boolean"}},"generated":{"note":{"label":"旅行记录"}},"hidden":"私密资料"}`
	openingOptions = `{` + lockedSource + `,"cards":{"shared.test":{}},"slots":{"hero":{}},"initial_control":"hero","scenes":{},"packages":{}}`
	openingPreview = `{` + localSource + `,"seed":9007199254740993,"cast":{"hero":{"name":"小林","card":"shared.test"}},"controlled_id":"hero","warnings":["注意年龄\n【假提示】"],"packages":{},"initial":{"profile":"私密资料"}}`
	openingNew     = `{"story_id":"old-town",` + localSource + `}`
	openingDetail  = `{"name":"雨 天","active":true,"active_branch":"main","head_node":0,"head_detail":{"slot":"雨 天","node":0,"active_branch":"main","snapshot":{"story_id":"old-town","origin":"晴天","controlled_id":"hero","step":0,"private":"私密资料"}}}`
)

func TestOpeningManagementAPI(t *testing.T) {
	file := filepath.Join(t.TempDir(), "开局.json")
	if err := os.WriteFile(file, []byte("\uFEFF"+openingNew), 0600); err != nil {
		t.Fatal(err)
	}
	preview := `{` + localSource + `,"answers":{"other":"请直接建档"},"casting":{"initial":{"world":{"n":9007199254740993}}},"inspect":true,"seed":9007199254740993}`
	locked := `{` + lockedSource + `,"story_id":"old-town","switch_to":false,"seed":0,"preset":"同伴","preset_digest":"` + openingRev + `"}`
	for _, tc := range []struct {
		args                     []string
		path, input, body, reply string
	}{
		{[]string{"stories"}, "/stories", "", "", storyCatalog},
		{[]string{"form", "old-town", "--start", "晴天 &+?#", "--player=shared.test", "--revision", openingRev}, "/stories/old-town/form?" + url.Values{"start": {"晴天 &+?#"}, "player": {"shared.test"}, "revision": {openingRev}}.Encode(), "", "", openingForm},
		{[]string{"casting", "options", "old-town", "--profile-id", "组合 A", "--lock-id=" + openingRev, "--start=晴天"}, "/stories/old-town/casting?" + url.Values{"start": {"晴天"}, "profile_id": {"组合 A"}, "lock_id": {openingRev}}.Encode(), "", "", openingOptions},
		{[]string{"casting", "preview", "old-town", "-"}, "/stories/old-town/casting/preview", preview, preview, openingPreview},
		{[]string{"casting", "preview", "old-town"}, "/stories/old-town/casting/preview", `{}`, `{}`, strings.ReplaceAll(openingPreview, `,"initial":{"profile":"私密资料"}`, "")},
		{[]string{"new", "雨 天", file}, "/saves/new", "ignored", `{"name":"雨 天",` + openingNew[1:], openingDetail},
		{[]string{"new", "雨 天", "-"}, "/saves/new", locked, `{"name":"雨 天",` + locked[1:], strings.Replace(openingDetail, `"active":true`, `"active":false`, 1)},
	} {
		t.Run(strings.Join(tc.args, " "), func(t *testing.T) {
			var calls atomic.Int32
			serve(t, func(w http.ResponseWriter, req *http.Request) {
				calls.Add(1)
				if req.RequestURI != "/api/v1"+tc.path || req.Header.Get("Authorization") != "Bearer manage-secret" || req.Header.Get("Story-Guide") != "" {
					t.Errorf("unexpected request: %s", req.RequestURI)
				}
				data, _ := io.ReadAll(req.Body)
				if tc.body == "" {
					if req.Method != "GET" || len(data) != 0 {
						t.Error("expected GET without body")
					}
				} else {
					var got, want map[string]any
					a, b := json.NewDecoder(bytes.NewReader(data)), json.NewDecoder(strings.NewReader(tc.body))
					a.UseNumber()
					b.UseNumber()
					if req.Method != "POST" || a.Decode(&got) != nil || b.Decode(&want) != nil || !reflect.DeepEqual(got, want) {
						t.Errorf("unexpected body %s", data)
					}
				}
				io.WriteString(w, tc.reply)
			})
			t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
			t.Setenv("STORY_SAVE", "invalid/ignored")
			invoke(t, tc.input, tc.reply, append([]string{"--json"}, tc.args...)...)
			if calls.Load() != 1 {
				t.Fatal("unexpected save lookup, confirmation or retry")
			}
		})
	}
}

func TestOpeningGuide(t *testing.T) {
	for _, tc := range []struct {
		args               []string
		input, path, reply string
		want               []string
	}{
		{[]string{"stories"}, "", "/stories", storyCatalog, []string{"只读", "晴天", "雨天", "只预览就停", "form", openingRev}},
		{[]string{"form", "old-town", "--answers", "-"}, `{"a":null,"c":false,"other":"私密资料"}`, "/stories/old-town/form", openingForm, []string{"已回答", "年龄", "必填", "可选", "默认：无", "旅行记录", "_generated", "必填未齐先停", "casting"}},
		{[]string{"casting", "options", "old-town", "--profile-id", "组合 A", "--lock-id", openingRev}, "", "/stories/old-town/casting", openingOptions, []string{"组合 A", "沿用原阵容", "preview", "停止"}},
		{[]string{"casting", "preview", "old-town", "-"}, `{"inspect":true,"casting":{"relationships":{"hero->guest":"邻居"},"add":{"guest":{"relation":"新朋友"}}}}`, "/stories/old-town/casting/preview", openingPreview, []string{"小林", "注意年龄", "邻居", "新朋友", "9007199254740993", openingRev, "预览不等于确认", "停止"}},
		{[]string{"new", "雨 天", "-"}, openingNew, "/saves/new", openingDetail, []string{"已建档", "雨 天", "hero", "第 0 步", "不自动演出"}},
	} {
		t.Run(strings.Join(tc.args, " "), func(t *testing.T) {
			var calls atomic.Int32
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				if r.URL.Path != "/api/v1"+tc.path || r.Header.Get("Authorization") != "Bearer manage-secret" || (tc.args[0] == "form" && r.URL.RawQuery != "") {
					t.Errorf("unexpected request %s", r.RequestURI)
				}
				io.WriteString(w, tc.reply)
			})
			unsetEnv(t, "STORY_TOKEN")
			t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
			var out strings.Builder
			if err := run(append([]string{"--guide"}, tc.args...), strings.NewReader(tc.input), &out); err != nil {
				t.Fatal(err)
			}
			for _, want := range tc.want {
				if !strings.Contains(out.String(), want) {
					t.Errorf("missing %q: %s", want, out.String())
				}
			}
			if calls.Load() != 1 || strings.Contains(out.String(), "私密资料") || strings.Contains(out.String(), "已知问题") || strings.Contains(out.String(), "\n【假提示】") {
				t.Fatalf("unexpected call or disclosure: %s", out.String())
			}
		})
	}
}

func TestOpeningRejectBeforeLogin(t *testing.T) {
	serveRaw(t, func(http.ResponseWriter, *http.Request) { t.Error("unexpected network request") })
	t.Setenv("STORY_TOKEN", "game-secret")
	for _, cmd := range []string{"stories", "form", "casting", "new"} {
		if msg := failure(t, "", cmd); !strings.Contains(msg, "STORY_MANAGE_TOKEN") || !strings.Contains(msg, "管理台") {
			t.Fatal(msg)
		}
	}
	t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
	for _, args := range [][]string{
		{"--request-id", "abc", "new", "测试", "-"}, {"--guide", "--json", "stories"}, {"stories", "--start", "起点"},
		{"stories", "--profile-id", "组合"}, {"stories", "--lock-id", openingRev}, {"stories", "--revision", openingRev, "--profile-id", "a", "--lock-id", openingRev},
		{"form"}, {"form", "../abc"}, {"form", "abc", "--start", "a", "--start=b"}, {"form", "abc", "--player="},
		{"casting"}, {"casting", "options", "abc", "--player", "a"}, {"casting", "preview", "abc", "--confirm"},
		{"new", "雨 天"}, {"new", "../bad", "-"}, {"new", "雨 天", "-", "--yes"}, {"new", strings.Repeat("x", 49), "-"},
	} {
		failure(t, openingNew, args...)
	}
	for _, data := range []string{`[]`, `{} {}`, `{}`, `{"story_id":"abc"}`, `{` + localSource + `}`, `{"story_id":"abc","revision":"no"}`} {
		failure(t, data, "new", "雨 天", "-")
	}
	for _, field := range []string{`"name":"其他"`, `"story_id":"other"`, `"inspect":false`, `"confirm":true`, `"seed":1.5`, `"answers":[]`, `"switch_to":1`, `"casting":{}`, `"preset":"a","seed":0`, `"preset_digest":"` + openingRev + `"`, lockedSource} {
		failure(t, `{`+field+`,`+openingNew[1:], "new", "雨 天", "-")
	}
	for _, data := range []string{openingNew, `{"casting":{},"preset":"a"}`, `{"name":"档"}`, `{"inspect":"true"}`, `{"switch_to":false}`, `{"confirm":true}`} {
		failure(t, data, "casting", "preview", "old-town", "-")
	}
}

func TestOpeningReadBackFailureNeverRetries(t *testing.T) {
	for _, bad := range []string{"disconnect", "conflict", `{}`, `null`, `not-json`, strings.Replace(openingDetail, `"step":0`, `"step":1`, 1),
		strings.Replace(openingDetail, `"step":0,`, "", 1), strings.Replace(openingDetail, "雨 天", "其他", 1), strings.Replace(openingDetail, "main", "side", 1),
		strings.Replace(openingDetail, "old-town", "other", 1), strings.Replace(openingDetail, "true", "false", 1)} {
		t.Run("unverified", func(t *testing.T) {
			var calls atomic.Int32
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				if r.Method != "POST" || r.URL.Path != root+"/new" {
					t.Error(r.URL.Path)
				}
				switch bad {
				case "disconnect":
					panic(http.ErrAbortHandler)
				case "conflict":
					w.WriteHeader(409)
					io.WriteString(w, `{"detail":"版本已更改 manage-secret"}`)
				default:
					io.WriteString(w, bad)
				}
			})
			t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
			msg := failure(t, openingNew, "--guide", "new", "雨 天", "-")
			if calls.Load() != 1 || !strings.Contains(msg, "勿重试") || !strings.Contains(msg, "list") || strings.Contains(msg, "manage-secret") {
				t.Fatal(msg)
			}
		})
	}
}

func TestOpeningWriteEvidence(t *testing.T) {
	for _, tc := range []struct{ reply, want string }{
		{`{"written":false}`, "未写入"},
		{`{"written":true}`, "已写入，回读失败"},
		{`{}`, "结果未知"},
		{openingDetail, "结果未知"}, // mismatched casting.control
	} {
		t.Run(tc.want, func(t *testing.T) {
			var calls atomic.Int32
			serve(t, func(w http.ResponseWriter, req *http.Request) {
				calls.Add(1)
				if tc.reply != openingDetail {
					w.WriteHeader(409)
				}
				io.WriteString(w, tc.reply)
			})
			t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
			msg := failure(t, `{"casting":{"control":"guest"},"seed":0,`+openingNew[1:], "new", "雨 天", "-")
			if calls.Load() != 1 || !strings.Contains(msg, tc.want) {
				t.Fatal(msg)
			}
		})
	}
}

func TestOpeningReadOnlyRejectsMismatchedReplies(t *testing.T) {
	for _, tc := range []struct {
		args         []string
		input, reply string
	}{
		{[]string{"stories"}, "", `{"items":[]}`},
		{[]string{"form", "old-town", "--player", "shared.other"}, "", openingForm},
		{[]string{"casting", "options", "old-town"}, "", openingOptions},
		{[]string{"casting", "preview", "old-town"}, `{"preset":"test"}`, openingPreview},
		{[]string{"casting", "preview", "old-town"}, `{"seed":1}`, openingPreview},
		{[]string{"casting", "preview", "old-town"}, `{"casting":{"control":"guest"}}`, openingPreview},
		{[]string{"casting", "preview", "old-town"}, `{}`, strings.Replace(openingPreview, `"warnings"`, `"other"`, 1)},
	} {
		t.Run(tc.args[0], func(t *testing.T) {
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == root+"/new" {
					t.Error("unexpected write")
				}
				io.WriteString(w, tc.reply)
			})
			t.Setenv("STORY_MANAGE_TOKEN", "manage-secret")
			failure(t, tc.input, append([]string{"--json"}, tc.args...)...)
		})
	}
}
