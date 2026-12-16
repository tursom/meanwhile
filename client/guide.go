package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/url"
	"slices"
	"strconv"
	"strings"
)

type guideTemplate struct {
	ID, Variant string
	Version     int
}

func (t guideTemplate) valid(key string) bool {
	return guideKey.MatchString(key) && t.ID == key && t.Version > 0 && guideKey.MatchString(t.Variant)
}

type guidePlan struct {
	Format, Stage, Status, Topic, Decision string
	Target                                 struct {
		Save, Branch, Version string
		Regenerate            bool
	}
	Template    guideTemplate
	Constraints []struct {
		Code, Text string
		Template   guideTemplate
	}
	Evidence [][]any
	Next     struct {
		Op       string
		Requires []string
	}
	More []string
}

type guideResponse struct {
	result
	Guide, Material, Data json.RawMessage
	Cursor                string
}

type guideRequest struct {
	stage, file string
	regenerate  bool
	resuming    bool
}

// Derive the operation from the request we actually sent, not from report text.
func guideOperation(endpoint string, body any, args []string) guideRequest {
	r := guideRequest{stage: "query", file: "turn.json"}
	switch {
	case strings.HasPrefix(endpoint, "/context?"):
		u, _ := url.Parse(endpoint)
		r.stage, r.regenerate = "context", u.Query().Get("regenerate") == "true"
		r.resuming = u.Query().Get("since") != "" && u.Query().Get("mode") != "full" && !r.regenerate
	case strings.HasPrefix(endpoint, "/guide?"):
		r.stage = "help"
	case endpoint == "/query":
		q := body.(map[string]any)
		if q["draft"] != nil && previewOptions(args) == 1 {
			forward, file, _ := previewFile(args, 1)
			r.stage, r.file = "preview", file
			if slices.Contains(forward, "--director") {
				r.stage, r.file = "director", "turn.json"
			}
			r.regenerate = slices.Contains(forward, "--regenerate")
		}
	}
	return r
}

func decodeNumbers(data []byte, dst any) error {
	d := json.NewDecoder(bytes.NewReader(data))
	d.UseNumber()
	return d.Decode(dst)
}

func evidenceExists(data []byte, paths [][]any) bool {
	if len(paths) == 0 {
		return paths != nil
	}
	var root map[string]any
	if decodeNumbers(data, &root) != nil {
		return false
	}
	for _, path := range paths {
		if len(path) == 0 || path[0] == "guide" {
			return false
		}
		var value any = root
		for _, key := range path {
			switch k := key.(type) {
			case string:
				obj, _ := value.(map[string]any)
				value = obj[k]
			case json.Number:
				i, err := strconv.Atoi(k.String())
				list, _ := value.([]any)
				if err != nil || i < 0 || i >= len(list) {
					return false
				}
				value = list[i]
			default:
				return false
			}
			if value == nil {
				return false
			}
		}
	}
	return true
}

func (g guidePlan) valid(opt options, req guideRequest, r guideResponse, data []byte) bool {
	t := g.Target
	if g.Format != "guide/1" || g.Stage != req.stage || t.Save != opt.save || t.Branch != opt.branch || t.Regenerate != req.regenerate ||
		strings.TrimSpace(g.Decision) == "" || g.Constraints == nil || g.Next.Requires == nil || g.More == nil ||
		!g.Template.valid(g.Topic) && !(g.Template.ID == "recovery.fallback" && g.Next.Op == "stop") {
		return false
	}
	if g.Stage != "query" && !validHex(t.Version, 16) {
		return false
	}
	switch g.Status {
	case "read_only", "needs_input", "revise", "review", "stop":
	default:
		return false
	}
	switch g.Next.Op {
	case "help", "read", "scene", "locate", "preview", "director", "commit", "stop":
	default:
		return false
	}
	if r.Version != "" && r.Version != t.Version || r.Save != "" && r.Save != t.Save || r.Branch != "" && r.Branch != t.Branch {
		return false
	}
	switch g.Stage {
	case "context":
		if !opt.matches(r.result) || r.Cursor == "" || g.Next.Op == "commit" && r.Mode != "full" ||
			(r.Mode != "full" && r.Mode != "turn" && r.Mode != "delta") {
			return false
		}
	case "preview", "director":
		var report struct {
			Version    string
			Valid      *bool
			Outcomes   []json.RawMessage
			Simulation *struct {
				Status, Reason string
				End            *int `json:"actual_end_time"`
				Target         *int `json:"target_time"`
				Director       *struct{ Requests, Deferred, Discarded []json.RawMessage }
			}
		}
		if json.Unmarshal(r.Data, &report) != nil || report.Version != t.Version {
			return false
		}
		if g.Next.Op == "commit" {
			if report.Valid != nil && !*report.Valid || report.Outcomes == nil {
				return false
			}
			s := report.Simulation
			if g.Topic == "simulation.breakpoint" {
				if s == nil || s.Status != "interrupted" || s.Reason == "" || s.End == nil || s.Target == nil ||
					*s.End < 0 || *s.End > *s.Target || s.Director == nil || len(s.Director.Requests) != 0 ||
					len(s.Director.Deferred) != 0 || len(s.Director.Discarded) != 0 || !slices.Contains(g.Next.Requires, "stop_at_interrupt") {
					return false
				}
			} else if s != nil && s.Status != "dry_run_ok" {
				return false
			}
		}
	}
	for _, c := range g.Constraints {
		if !c.Template.valid(c.Code) || strings.TrimSpace(c.Text) == "" {
			return false
		}
	}
	for _, topic := range g.More {
		if !guideKey.MatchString(topic) {
			return false
		}
	}
	return evidenceExists(data, g.Evidence)
}

func (opt options) fullRead(regenerate bool) string {
	args := []string{"context", "--mode", "full"}
	if regenerate {
		args = append(args, "--regenerate")
	}
	return opt.guideCommand(args...)
}

func (opt options) previewCommand(file string, director, regenerate bool) string {
	args := []string{"graph", "preview", "--brief"}
	if director {
		args = append(args, "--director")
	}
	if regenerate {
		args = append(args, "--regenerate")
	}
	if !director && file != "-" {
		if strings.HasPrefix(file, "--") {
			args = append(args, "--file="+file)
		} else {
			args = append(args, "--file", file)
		}
	}
	return opt.guideCommand(args...)
}

// Only the explicit operation and verified prerequisites can select a command.
// In particular a probe, help or historical query cannot suggest a commit.
func (g guidePlan) nextCommand(opt options, req guideRequest) string {
	base := false
	for _, pre := range g.Next.Requires {
		switch pre {
		case "same_base":
			base = true
		case "stop_at_interrupt":
			if g.Topic != "simulation.breakpoint" || g.Next.Op != "commit" {
				return ""
			}
		case "review_sources":
			if g.Next.Op != "preview" {
				return ""
			}
		default:
			return ""
		}
	}
	if g.Status == "stop" || g.Stage == "query" || g.Status != "read_only" && g.Next.Op != "preview" && g.Next.Op != "commit" {
		return ""
	}
	switch g.Next.Op {
	case "help":
		if len(g.More) > 0 {
			return opt.guideCommand("help", g.More[0])
		}
	case "read":
		return opt.fullRead(req.regenerate)
	case "scene":
		return opt.guideCommand("scene")
	case "locate":
		if validHex(g.Target.Version, 16) {
			return "将名称换为实际检索词：\n" + opt.guideCommand("graph", "locate", "--version", g.Target.Version, "--name", "名称")
		}
	case "director":
		if base && g.Stage == "context" && g.Topic == "simulation.director" {
			return opt.previewCommand("-", true, req.regenerate)
		}
	case "preview":
		if base && (g.Stage == "context" && g.Status == "read_only" || g.Stage == "preview" || g.Stage == "director") && g.Topic != "simulation.pending" {
			return "核对基线，按提示准备完整私有草稿后只读预演：\n" + opt.previewCommand(req.file, false, req.regenerate)
		}
	case "commit":
		ordinary := g.Stage == "context" && g.Status == "read_only" && g.Topic == "onboarding.ordinary" && !req.regenerate
		review := g.Stage == "preview" && g.Status == "review" && (g.Topic == "simulation.review" || g.Topic == "simulation.breakpoint")
		expected := []string{"same_base"}
		if g.Topic == "simulation.breakpoint" {
			expected = append(expected, "stop_at_interrupt")
		}
		if !ordinary && !review || strings.HasPrefix(req.file, "--") || !slices.Equal(g.Next.Requires, expected) {
			return ""
		}
		// A newer server may introduce a blocking constraint we cannot interpret.
		for _, c := range g.Constraints {
			switch c.Code {
			case "narration.control", "narration.material", "narration.view", "authoring.status", "cognition.memory",
				"cognition.layered", "cognition.matters", "cognition.relevant", "cognition.speech", "cognition.recognition",
				"simulation.resources", "simulation.regenerate", "simulation.switch", "simulation.results", "building.ticket",
				"interaction.transfer", "interaction.transfer_review", "simulation.no_actions":
			default:
				return ""
			}
		}
		args := []string{"commit", g.Target.Version, req.file}
		msg := "仅在玩家确实要推进、与 context 同版本且效果已核对时，同一私有草稿提交一次；改稿先复验。"
		if req.regenerate {
			msg += "保留原分支和原输入，先将新分支名替换为玩家指定的未用名称。"
			args = append(args, "--regenerate", "新分支名")
		}
		return msg + "\n" + opt.guideCommand(args...)
	}
	return ""
}

func (opt options) guideRead(req guideRequest, r guideResponse, data []byte) (string, error) {
	var g guidePlan
	var materials []struct {
		Kind  string
		Value json.RawMessage
	}
	valid := decodeNumbers(r.Guide, &g) == nil && g.valid(opt, req, r, data)
	var b strings.Builder
	if req.stage == "context" {
		valid = json.Unmarshal(r.Material, &materials) == nil && len(materials) > 0 && valid
		for _, m := range materials {
			valid = valid && guideKey.MatchString(m.Kind) && m.Value != nil
		}
		length := opt.length
		if length == "" && r.NarrationHint == "" {
			var err error
			length, err = narrationLength(nil)
			if err != nil {
				return "", err
			}
		}
		if length != "" && length != "自动" {
			fmt.Fprintln(&b, "【正文篇幅】"+length+"，不含状态栏；只展开当前互动，不代玩家行动。")
		} else if length == "" && valid {
			fmt.Fprintln(&b, r.NarrationHint)
		}
	}
	if !valid {
		fmt.Fprintln(&b, localFallback)
		switch {
		case r.Text != nil && *r.Text != "":
			fmt.Fprintln(&b, guideJSON(*r.Text))
		case len(r.Material) != 0:
			fmt.Fprintln(&b, guideJSON(r.Material))
		case len(r.Data) != 0:
			fmt.Fprintln(&b, guideJSON(r.Data))
		default:
			return "", fmt.Errorf("%s API 缺少只读资料", localFallback)
		}
		return b.String(), nil
	}
	fmt.Fprintf(&b, "【主持 · %s / %s · %s · %s · 只读】\n", guideJSON(opt.save), guideJSON(opt.branch), g.Target.Version, g.Stage)
	if req.stage == "context" {
		fmt.Fprintf(&b, "【上下文】%s cursor=%s\n", r.Mode, guideJSON(r.Cursor))
		if req.resuming && r.Mode == "full" {
			fmt.Fprintln(&b, localReset)
		}
		if !req.regenerate && plainArg.MatchString(r.Cursor) && !strings.HasPrefix(r.Cursor, "-") {
			fmt.Fprintln(&b, localCursor+"\n"+opt.guideCommand("context", "--since", r.Cursor))
		}
	}
	useDraft := opt.look && g.Stage == "context" && g.Status == "read_only" && (g.Topic == "onboarding.ordinary" || g.Topic == "onboarding.preview") && g.nextCommand(opt, req) != ""
	for _, c := range g.Constraints {
		if useDraft && (c.Code == "building.prepare" || c.Code == "building.review" || c.Code == "interaction.transfer") {
			continue
		}
		fmt.Fprintln(&b, c.Text)
	}
	switch req.stage {
	case "context":
		fmt.Fprintln(&b, "【现场资料 · 数据】")
		for _, m := range materials {
			if useDraft && m.Kind == "building" {
				continue
			}
			fmt.Fprintf(&b, "%s: %s\n", m.Kind, guideJSON(m.Value))
		}
	case "preview", "director", "query":
		fmt.Fprintln(&b, "【只读结果 · 数据】")
		if r.Data != nil && string(r.Data) != "null" {
			fmt.Fprintln(&b, guideJSON(r.Data))
		} else if r.Text != nil {
			fmt.Fprintln(&b, guideJSON(*r.Text))
		}
	}
	if useDraft {
		b.WriteString("【现在判断】" + localDraftstart + "\n")
		fmt.Fprintln(&b, opt.guideCommand("draft", "new", "--stdin"))
		return b.String(), nil
	}
	fmt.Fprintln(&b, "【现在判断】"+g.Decision)
	if command := g.nextCommand(opt, req); command != "" {
		fmt.Fprintln(&b, command)
		if g.Next.Op == "commit" && req.stage == "context" {
			fmt.Fprintln(&b, "不确定效果时先只读预演：\n"+opt.previewCommand(req.file, false, false))
		}
	} else if g.Next.Op != "stop" {
		fmt.Fprintln(&b, "下一步条件未核实，只读核对，到这里先停。")
	}
	return b.String(), nil
}
