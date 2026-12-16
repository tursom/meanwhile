package main

import (
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"

	"story/internal/story"
)

func readDraftText(args []string, in io.Reader) (string, error) {
	if len(args) > 1 || len(args) == 1 && args[0] != "--stdin" && args[0] != "-" {
		return "", errors.New("请从标准输入传入纯文本，不能把正文或玩家原文放在命令行。")
	}
	b, err := readLimited(in, 16<<20)
	if err != nil || !utf8.Valid(b) || strings.TrimSpace(string(b)) == "" {
		return "", errors.New("需要非空 UTF-8 文本。")
	}
	return string(b), nil
}

func (d *draftSession) create(args []string) error {
	if d.state.Phase != "" && d.state.Phase != "committed" {
		return d.failure("ACTIVE_DRAFT", "未新建。查看 draft show；确认放弃才用 draft discard。")
	}
	c := draftContent{}
	if len(args) > 0 {
		text, err := readDraftText(args, d.in)
		if err != nil {
			return d.failure("INVALID_INPUT", err.Error())
		}
		c.Input = text
	}
	var r guideResponse
	info := exchangeInfo{negotiate: true}
	data, err := d.api.exchange(http.MethodGet, d.path+"/context?mode=full&keywords=", nil, &r, &info)
	if err != nil {
		return d.failure("CONTEXT_FAILED", err.Error())
	}
	var g guidePlan
	if r.Mode != "full" || decodeNumbers(r.Guide, &g) != nil || !g.valid(d.opt, guideRequest{stage: "context"}, r, data) || g.Status != "read_only" || (g.Next.Op != "commit" && g.Next.Op != "preview") || g.Topic == "simulation.domain" {
		return d.failure("UNSUPPORTED_CONTEXT", "当前现场需要专项流程或协议不完整。先 look，待选、导演或独立域请按原指引处理。")
	}
	projection, err := story.Project(r.Material)
	if err != nil {
		return d.problem(err)
	}
	content, _ := json.Marshal(c)
	next := d.state
	if err := next.New(d.key, r.Version, projection, content); err != nil {
		return d.problem(err)
	}
	if err := d.persist(next, "new"); err != nil {
		return err
	}
	return d.output("new", "目标 "+guideJSON(d.opt.save)+" / "+guideJSON(d.opt.branch)+" 基线 "+r.Version+"\n"+localDraftzero+"\n"+d.next(), nil)
}

func (d *draftSession) edit(op string, args []string) error {
	c, err := d.content()
	if err != nil {
		return err
	}
	actions := d.state.Actions
	var text string
	var patch json.RawMessage
	if op == "patch" || op == "action" && len(args) > 0 && args[0] == "patch" {
		if len(args) > 0 && args[len(args)-1] == "--stdin" {
			args = args[:len(args)-1]
		}
		patch, err = readObject("-", d.in)
		if err != nil {
			return d.failure("INVALID_PATCH", err.Error())
		}
		if op == "patch" && len(args) == 2 && args[0] == "--action" {
			op, args = "action", []string{"patch", args[1]}
		}
	}
	switch op {
	case "input", "text":
		value, err := readDraftText(args, d.in)
		if err != nil {
			return d.failure("INVALID_TEXT", err.Error())
		}
		if op == "input" {
			c.Input = value
		} else {
			c.Narration = value
		}
	case "time":
		if len(args) != 1 {
			return d.failure("INVALID_TIME", localDrafttime)
		}
		minutes, err := strconv.Atoi(args[0])
		if err != nil || minutes < 0 {
			return d.failure("INVALID_TIME", localDrafttime)
		}
		c.Minutes = &minutes
	case "patch":
		if len(args) != 0 {
			return d.failure("INVALID_PATCH", "draft patch [--action 动作ID] --stdin")
		}
		var fields map[string]json.RawMessage
		if json.Unmarshal(patch, &fields) != nil || len(fields) == 0 {
			return d.failure("INVALID_PATCH", "请传需要替换的字段。")
		}
		for k := range fields {
			switch k {
			case "ticket", "protocol", "replies", "building", "draft":
				return d.failure("TICKET_IN_PAYLOAD", localDraftticket)
			case "input", "minutes", "narration":
			default:
				return d.failure("INVALID_PATCH", "仅支持 input / minutes / narration，动作使用 draft patch --action ID。")
			}
		}
		if json.Unmarshal(patch, &c) != nil || c.Minutes != nil && *c.Minutes < 0 || slices.ContainsFunc([]string{"input", "minutes", "narration"}, func(k string) bool { return string(fields[k]) == "null" }) {
			return d.failure("INVALID_PATCH", "请传字符串或非负整数分钟，不接受 null。")
		}
	case "action":
		actions, text, err = story.Action(d.state.Projection, actions, args, patch)
		if err != nil {
			return d.problem(err)
		}
		if actions == nil {
			return d.output(op, text, nil)
		}
	}
	content, err := json.Marshal(c)
	if err != nil {
		return err
	}
	next := d.state
	if err := next.Edit(content, actions); err != nil {
		return d.problem(err)
	}
	if err := d.persist(next, op); err != nil {
		return err
	}
	return d.output(op, strings.TrimSpace(text+"\n"+d.next()), nil)
}

func (d *draftSession) payload(submit bool) (json.RawMessage, error) {
	s := &d.state
	if err := s.CanPreview(); err != nil {
		return nil, d.problem(err)
	}
	c, err := d.content()
	if err != nil {
		return nil, err
	}
	if strings.TrimSpace(c.Input) == "" {
		return nil, d.failure("MISSING_INPUT", localDraftinput)
	}
	if c.Minutes == nil {
		return nil, d.failure("MISSING_MINUTES", localDrafttime)
	}
	if strings.TrimSpace(c.Narration) == "" {
		return nil, d.failure("MISSING_NARRATION", localDrafttext)
	}
	for _, a := range s.Actions {
		c.Actions = append(c.Actions, a.Payload)
	}
	draft, err := json.Marshal(c)
	if err != nil {
		return nil, err
	}
	request, err := story.BuildingPayload(draft, s.Envelope, s.Pending, submit)
	if err != nil {
		return nil, d.problem(err)
	}
	return request, nil
}
