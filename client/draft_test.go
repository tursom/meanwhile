package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"reflect"
	"strings"
	"sync/atomic"
	"testing"
	"unicode/utf8"
)

const kitchenMaterial = `[
 {"kind":"story","value":{"controlled_id":"player"}},
 {"kind":"perceptions","value":{"observers":["player"],"scene":"kitchen","people":{"player":""},"details":{"brewer":"台面上的咖啡机"}}},
 {"kind":"building","value":{"protocol":"building/1","actions":{"building.Prepare":{}},"sources":["brewer"],"recipes":["brew"]}},
 {"kind":"narrator","value":{"controlled_id":"player","characters":{"player":{"spatial":{"scene":"kitchen"},"inventory":["grounds"]}},"items":{"grounds":{"name":"咖啡粉"}},"components":{"item:grounds":{"reality.Material":{}}}}}
]`

func TestDraftKitchen(t *testing.T) {
	const player = "我用咖啡机煮咖啡。"
	const prose = "‘引号’和 \"Markdown\"\n不展开 $HOME `code`。\n"
	const view = "  一杯咖啡。\n"
	for _, mode := range []string{"ok", "lost", "stale", "edit"} {
		t.Run(mode, func(t *testing.T) {
			var commits, verifies atomic.Int32
			var frozen atomic.Value
			var stale atomic.Bool
			serve(t, func(w http.ResponseWriter, r *http.Request) {
				put := func(data any) {
					if err := json.NewEncoder(w).Encode(data); err != nil {
						t.Error(err)
					}
				}
				switch r.URL.Path {
				case root:
					io.WriteString(w, `{"active_slot":"a","saves":[{"name":"a","active_branch":"main"}]}`)
				case root + "/a/branches/main/context":
					g := guideFixture("context", "onboarding.preview", "read_only", "preview")
					v := version
					if stale.Load() {
						v = "1111111111111111"
					}
					put(map[string]any{"save": "a", "branch": "main", "version": v, "node": 0, "step": 0, "cursor": "c", "mode": "full", "guide": g, "material": json.RawMessage(kitchenMaterial)})
				case root + "/a/branches/main/query":
					var q struct {
						Draft      json.RawMessage
						Command    string
						Args       []string
						Structured bool
					}
					if json.NewDecoder(r.Body).Decode(&q) != nil || q.Command != "graph" || !q.Structured || r.Header.Get("Story-Guide") != "1" {
						t.Error("invalid rehearsal")
					}
					var envelope struct {
						Protocol string
						Draft    json.RawMessage
						Replies  map[string]any
						Ticket   string
					}
					json.Unmarshal(q.Draft, &envelope)
					if envelope.Ticket != "" {
						t.Error("preview must not reuse ticket")
					}
					first := envelope.Protocol == ""
					g := guideFixture("preview", "simulation.review", "review", "commit")
					b := map[string]any{"protocol": "building/1", "path": "review", "requests": []any{}}
					if first {
						g = guideFixture("preview", "building.source_match", "needs_input", "preview")
						b["requests"] = json.RawMessage(`[{"kind":"source_match","task_id":"opaque","projection":{"action_id":"source","key":"brewer","scene":"kitchen","text":"台面上的咖啡机","item":"device"},"reply":{"action_id":"source","source_matches":true}}]`)
					} else {
						if envelope.Protocol != "building/1" || envelope.Replies["opaque"] == nil {
							t.Error("missing reply")
						}
						b["ticket"] = strings.Repeat("b", 64)
					}
					put(map[string]any{"guide": g, "data": map[string]any{"version": version, "valid": !first, "building": b, "outcomes": []any{}}})
				case root + "/a/branches/main/turns", root + "/a/branches/main/turns/verify":
					var q commitRequest
					if json.NewDecoder(r.Body).Decode(&q) != nil || q.Version != version || q.RequestID == "" {
						t.Error("invalid frozen request")
					}
					var e struct {
						Draft            draftContent
						Protocol, Ticket string
						Replies          map[string]any
					}
					if json.Unmarshal(q.Turn, &e) != nil || e.Protocol != "building/1" || e.Ticket != strings.Repeat("b", 64) || e.Replies["opaque"] == nil || e.Draft.Narration != prose || e.Draft.Input != player || len(e.Draft.Actions) != 1 {
						t.Error("invalid turn")
					}
					if strings.HasSuffix(r.URL.Path, "verify") {
						if !reflect.DeepEqual(q, frozen.Load()) {
							t.Error("changed verify request")
						}
						if verifies.Add(1) == 1 {
							w.WriteHeader(404)
							return
						}
					} else {
						commits.Add(1)
						frozen.Store(q)
						if err := run([]string{"draft", "discard"}, strings.NewReader(""), io.Discard); err == nil {
							t.Error("mutation during submit")
						}
						if mode == "lost" {
							w.WriteHeader(502)
							return
						}
					}
					put(map[string]any{"save": "a", "branch": "main", "version": "2222222222222222", "node": 1, "step": 1, "rendered": view})
				default:
					t.Error(r.URL.Path)
					w.WriteHeader(404)
				}
			})
			step := func(input string, args ...string) string {
				t.Helper()
				result := guideRun(t, input, args...)
				n := utf8.RuneCountInString(result)
				t.Logf("%s: %d chars", strings.Join(args, " "), n)
				if n > 480 && len(args) > 0 && args[0] != "look" || len(args) == 0 && n > 220 {
					t.Fatalf("long response: %s", result)
				}
				return result
			}
			guideContains(t, step(""), "look", "draft")
			guideContains(t, step("", "look"), "brewer", version)
			guideContains(t, step(player, "draft", "new", "--stdin"), "d1", "r1")
			guideContains(t, failure(t, "", "draft", "new"), "ACTIVE_DRAFT", "已保留")
			overview := step("", "draft", "action")
			guideContains(t, overview, "prepare --help")
			if utf8.RuneCountInString(overview) > 220 {
				t.Fatal("verbose operation overview")
			}
			guideContains(t, step("", "draft", "action", "prepare", "--help"), "brewer", "grounds", "brew")
			step("", "draft", "action", "prepare", "--device", "brewer", "--ingredient", "grounds", "--recipe", "brew")
			guideContains(t, failure(t, "", "draft", "preview"), "MISSING_MINUTES", "已保留")
			step("", "draft", "time", "2")
			step(prose, "draft", "text", "d1", "--stdin")
			guideContains(t, failure(t, `{"ticket":"bad"}`, "draft", "patch", "--stdin"), "TICKET_IN_PAYLOAD", "r4")
			guideContains(t, step("", "draft", "preview"), "awaiting_reply", "source_1", "--match")
			failure(t, "", "draft", "submit", "--revision", "4")
			failure(t, "", "draft", "reply", "bad", "--match")
			step("", "draft", "reply", "source_1", "--match")
			guideContains(t, step("", "draft", "preview"), "reviewed", "submit", "5")
			failure(t, "", "draft", "submit", "--revision", "4")
			submit := []string{"draft", "submit", "--revision", "5"}
			switch mode {
			case "stale":
				stale.Store(true)
				guideContains(t, failure(t, "", submit...), "STALE_BASE")
				if commits.Load() != 0 {
					t.Fatal("stale submitted")
				}
				return
			case "edit":
				step("修改正文", "draft", "text")
				failure(t, "", "draft", "submit", "--revision", "6")
				guideContains(t, step("", "draft", "preview"), "awaiting_reply")
				return
			case "lost":
				guideContains(t, failure(t, "", submit...), "SUBMIT_UNKNOWN", "recover")
				for _, args := range [][]string{submit, {"draft", "new"}, {"draft", "time", "1"}, {"draft", "discard"}, {"draft", "recover"}} {
					guideContains(t, failure(t, "", args...), "SUBMIT_UNKNOWN")
				}
				guideContains(t, step("", "draft", "status"), "request_id=", "recover")
			default:
				if !strings.HasSuffix(step("", submit...), view) {
					t.Error("changed receipt")
				}
			}
			if !strings.HasSuffix(step("", "draft", "recover"), view) {
				t.Error("changed recovered receipt")
			}
			failure(t, "", submit...)
			if commits.Load() != 1 {
				t.Fatal(fmt.Sprint("write count ", commits.Load()))
			}
		})
	}
}

func TestDraftInputTrailingNewline(t *testing.T) {
	var out strings.Builder
	d := draftSession{api: &apiClient{}, out: &out}
	d.state.Content = json.RawMessage(`{"input":"玩家原文\n"}`)
	if err := d.output("new", "", nil); err != nil || !strings.Contains(out.String(), localDraftnewline) {
		t.Fatal(out.String(), err)
	}
	if c, err := d.content(); err != nil || c.Input != "玩家原文\n" {
		t.Fatal("changed player input")
	}
}

// The eighteenth tool attempt in the archived trace was denied by the
// runner. Only the other seventeen invocations reached the CLI.
func TestDraftAskThenGive(t *testing.T) {
	const material = `[
 {"kind":"profiles","value":[{"instance_id":"keeper","identity":{"name":"安娜"}}]},
 {"kind":"perceptions","value":{"observers":["traveler"],"people":{"keeper":""}}},
 {"kind":"narrator","value":{"controlled_id":"traveler","characters":{"traveler":{"inventory":["traveler_gear_0"]},"keeper":{"inventory":[]}},"items":{"traveler_gear_0":{"name":"蓝皮书"}}}}
]`
	var count atomic.Int32
	var prior atomic.Value
	players := []string{"你还要这本书吗？", "我递给安娜，她接过去了。"}
	serve(t, func(w http.ResponseWriter, r *http.Request) {
		n := int(count.Load())
		v := []string{version, "2222222222222222", "3333333333333333"}[n]
		put := func(body any) { _ = json.NewEncoder(w).Encode(body) }
		check := func(raw json.RawMessage) {
			var turn draftContent
			if json.Unmarshal(raw, &turn) != nil || turn.Input != players[n] || len(turn.Actions) != n {
				t.Error("unexpected action count or input")
				return
			}
			if n == 1 {
				var action struct {
					Type  string
					Roles map[string]string
				}
				if json.Unmarshal(turn.Actions[0], &action) != nil || action.Type != "inventory.Give" || !reflect.DeepEqual(action.Roles, map[string]string{"actor": "character:traveler", "item": "item:traveler_gear_0", "recipient": "character:keeper"}) {
					t.Error("wrong transfer")
				}
			}
		}
		switch r.URL.Path {
		case root + "/a/branches/main/context":
			g := guideFixture("context", "onboarding.ordinary", "read_only", "commit")
			g["target"].(map[string]any)["version"] = v
			put(map[string]any{"save": "a", "branch": "main", "version": v, "node": n, "step": n, "cursor": "c", "mode": "full", "guide": g, "material": json.RawMessage(material)})
		case root + "/a/branches/main/query":
			var q struct{ Draft json.RawMessage }
			if err := json.NewDecoder(r.Body).Decode(&q); err != nil {
				t.Error(err)
			}
			check(q.Draft)
			g := guideFixture("preview", "simulation.review", "review", "commit")
			g["target"].(map[string]any)["version"] = v
			put(map[string]any{"guide": g, "data": map[string]any{"version": v, "valid": true, "outcomes": []any{}}})
		case root + "/a/branches/main/turns":
			var q commitRequest
			if json.NewDecoder(r.Body).Decode(&q) != nil || q.Version != v || q.RequestID == "" || q.RequestID == prior.Load() {
				t.Error("request identity")
			}
			check(q.Turn)
			prior.Store(q.RequestID)
			count.Add(1)
			put(map[string]any{"save": "a", "branch": "main", "node": n + 1, "step": n + 1, "version": []string{"2222222222222222", "3333333333333333"}[n], "rendered": "回执"})
		default:
			t.Error(r.URL.Path)
			w.WriteHeader(404)
		}
	})
	t.Setenv("STORY_SAVE", "a")
	step := func(input, cmd string) string { t.Helper(); return guideRun(t, input, strings.Fields(cmd)...) }
	step("", "")
	step("", "look")
	guideContains(t, step(players[0], "draft new --stdin"), "d1", "r1", "0 项")
	step("", "draft --help")
	step("", "draft time 1")
	step("她看向书。", "draft text --stdin")
	step("", "draft action")
	guideContains(t, step("", "draft preview"), "显式动作 0 项", "reviewed", "r3")
	step("", "draft submit d1 --revision 3")
	step("", "look")
	guideContains(t, step(players[1], "draft new --stdin"), "d2", "r4")
	step("", "draft action give --help")
	step("", "draft time 1")
	step("", "draft action give --item traveler_gear_0 --to keeper")
	step("她接过书。", "draft text --stdin")
	guideContains(t, step("", "draft preview"), "显式动作 1 项", "reviewed", "r7")
	step("", "draft submit d2 --revision 7")
	if count.Load() != 2 {
		t.Fatal("expected exactly two commits")
	}
}
