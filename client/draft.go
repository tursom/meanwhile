package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"

	"story/internal/contracts"
	"story/internal/story"
	"story/internal/workspace"
)

type draftSession struct {
	opt       options
	api       *apiClient
	path, key string
	store     *workspace.Store
	state     workspace.State
	in        io.Reader
	out       io.Writer
}

type draftContent struct {
	Input     string            `json:"input"`
	Narration string            `json:"narration"`
	Minutes   *int              `json:"minutes"`
	Actions   []json.RawMessage `json:"actions,omitempty"`
}

func draftOutput(opt options, out io.Writer, op, text string, value any) error {
	if opt.raw {
		return json.NewEncoder(out).Encode(map[string]any{"op": op, "text": text, "data": value})
	}
	_, err := fmt.Fprintln(out, text)
	return err
}

func (opt options) runDraft(api *apiClient, creds []credential, args []string, in io.Reader, out io.Writer) error {
	if (opt.save != "" && !validName(opt.save)) || (opt.branch != "" && !validName(opt.branch)) {
		return errors.New("无效的档名或分支名")
	}
	me, err := api.authenticate(creds, true)
	if err != nil {
		return err
	}
	var id identity
	if json.Unmarshal(me, &id) != nil || id.User == "" || id.Deployment == "" {
		return errors.New("无法核对工作区身份")
	}
	if opt.save == "" {
		list, _, err := api.list()
		if err != nil {
			return err
		}
		s, err := list.current()
		if err != nil {
			return err
		}
		opt.save = s.Name
		if opt.branch == "" {
			opt.branch = s.Branch
		}
	} else if opt.branch == "" {
		opt.branch = "main"
	}
	if !validName(opt.save) || !validName(opt.branch) {
		return errors.New("无效工作区目标")
	}
	scope, _ := json.Marshal([]string{api.root, id.Deployment, id.User, opt.save, opt.branch})
	key := fmt.Sprintf("%x", sha256.Sum256(scope))
	config, err := os.UserConfigDir()
	if err != nil {
		return err
	}
	store, err := workspace.Open(filepath.Join(config, "meanwhile", "drafts"), key)
	if err != nil {
		return err
	}
	defer store.Close()
	d := draftSession{opt: opt, api: api, path: "/saves/" + url.PathEscape(opt.save) + "/branches/" + url.PathEscape(opt.branch), key: key, store: store, in: in, out: out}
	found, err := store.Load(&d.state)
	if err != nil {
		return err
	}
	if found {
		crashed := d.state.Phase == workspace.Submitting
		if err := d.state.Resume(key); err != nil {
			return err
		}
		if crashed {
			if err := store.Save(d.state); err != nil {
				return err
			}
		}
	}
	return d.run(args)
}

func (d *draftSession) content() (draftContent, error) {
	var c draftContent
	if json.Unmarshal(d.state.Content, &c) != nil {
		return c, errors.New("工作区内容无效")
	}
	return c, nil
}

func (d *draftSession) cmd(args ...string) string {
	return d.opt.guideCommand(append([]string{"draft"}, args...)...)
}

func (d *draftSession) status() string {
	s := &d.state
	if s.Phase == "" {
		return "无活跃草稿。"
	}
	text := fmt.Sprintf("[%s r%d · %s]", s.ID(), s.Revision, s.Phase)
	if s.Locked() {
		return fmt.Sprintf("%s %s request_id=%s\n%s\n%s", text, s.Frozen.At.Format("2006-01-02T15:04:05Z07:00"), s.Frozen.ID, localDraftlost, d.cmd("recover", s.ID()))
	}
	c, _ := d.content()
	return fmt.Sprintf("%s 正文 %d 字，动作 %d", text, utf8.RuneCountInString(c.Narration), len(s.Actions))
}

func (d *draftSession) failure(code, detail string) error {
	d.opt.trace.ErrorCode(code)
	msg := "[" + code + "] " + detail
	if d.state.Phase != "" {
		msg += "\n" + d.status()
		if !d.state.Locked() && d.state.Phase != workspace.Committed {
			msg += " " + localDraftkept
		}
	}
	return errors.New(msg)
}

func (d *draftSession) problem(err error) error {
	var diag *contracts.DiagnosticEvent
	if !errors.As(err, &diag) {
		return d.failure("DRAFT_INVALID", err.Error())
	}
	msg := map[string]string{"ACTIVE_DRAFT": "未创建新草稿，先 draft show。", "REVISION_MISMATCH": "修订已变化，先 draft status。",
		"PENDING_INQUIRY": "请先核对待答项，见 draft status。", "PREVIEW_REQUIRED": "请先 draft preview。", "STALE_BASE": "现场已变化，请重读 look。",
		"NO_INQUIRY": "没有这个待答项，先 draft status。", "INVALID_REPLY": "无效选项或已经答复。", "AMBIGUOUS_REFERENCE": "请改用明确 ID 重试。",
		"INVALID_BUILDING": "来源确认或制作凭据不完整，停止提交。", "INVALIDATED_ACTION": "动作引用已失效，先 draft show。"}[diag.Code]
	if diag.Arg != "" {
		msg += " 参数=" + guideJSON(diag.Arg)
	}
	if len(diag.Candidates) > 0 {
		msg += " 候选=" + guideJSON(diag.Candidates)
	}
	if msg == "" {
		msg = "请检查 draft action 和 draft show。"
	}
	return d.failure(diag.Code, msg)
}

func (d *draftSession) save(next workspace.State) error {
	return d.persist(next, "")
}

func (d *draftSession) persist(next workspace.State, edit string) error {
	data, err := json.Marshal(next)
	if err != nil {
		return err
	}
	for _, secret := range d.api.secrets {
		escaped, _ := json.Marshal(secret)
		if bytes.Contains(data, escaped[1:len(escaped)-1]) {
			return errors.New("拒绝保存含凭据的草稿")
		}
	}
	if err := d.store.Save(next); err != nil {
		return fmt.Errorf("工作区持久化失败，请查 draft status，勿重交：%w", err)
	}
	if d.opt.trace != nil && edit != "" {
		d.traceEdit(edit, &next)
	}
	d.state = next
	return nil
}

func (d *draftSession) output(op, text string, extra any) error {
	if op == "new" || op == "input" || op == "patch" {
		if c, err := d.content(); err == nil && strings.HasSuffix(c.Input, "\n") {
			text = localDraftnewline + "\n" + text
		}
	}
	text = strings.TrimSpace(d.status() + "\n" + text)
	data := map[string]any{"id": d.state.ID(), "revision": d.state.Revision, "phase": d.state.Phase, "base_version": d.state.Base, "result": extra}
	if d.state.Phase == "" {
		delete(data, "id")
	}
	var buf bytes.Buffer
	if err := draftOutput(d.opt, &buf, op, text, data); err != nil {
		return err
	}
	return d.api.output(d.out, true, buf.Bytes(), "")
}

func (d *draftSession) next() string {
	s := &d.state
	switch s.Phase {
	case "":
		return d.cmd("new", "--stdin")
	case workspace.Committed:
		return "已提交。查看原回执用 draft recover；新回合用 draft new --stdin。"
	case workspace.Unknown, workspace.Submitting:
		return ""
	case workspace.Stale:
		return "现场已变化。先 look，再决定是否放弃原稿。"
	case workspace.Awaiting:
		var b strings.Builder
		for _, q := range s.Pending {
			if q.Answer == "" {
				fmt.Fprintf(&b, "%s %s\n%s\n%s\n", q.ID, guideJSON(q.Prompt), localDraftsource, d.cmd("reply", s.ID(), q.ID, "--match"))
			}
		}
		return b.String()
	case workspace.Reviewed:
		return "核对效果后仅提交一次：\n" + d.cmd("submit", s.ID(), "--revision", strconv.FormatUint(s.Revision, 10))
	}
	c, _ := d.content()
	switch {
	case c.Input == "":
		return localDraftinput
	case c.Minutes == nil:
		return localDrafttime
	case c.Narration == "":
		return localDrafttext
	case len(s.Actions) == 0:
		return localDraftnext
	default:
		return d.cmd("preview", s.ID())
	}
}

var draftID = regexp.MustCompile(`^d[0-9]+$`)

func (d *draftSession) run(argv []string) error {
	op, args := argv[0], argv[1:]
	s := &d.state
	if s.Locked() && op != "recover" && op != "status" {
		return d.failure("SUBMIT_UNKNOWN", "")
	}
	if op != "new" && len(args) > 0 && draftID.MatchString(args[0]) {
		if args[0] != s.ID() {
			return d.failure("DRAFT_MISMATCH", "草稿 ID 不符，见 draft status。")
		}
		args = args[1:]
	}
	if op == "new" {
		return d.create(args)
	}
	if op == "status" && len(args) == 0 {
		return d.output(op, d.next(), s.Pending)
	}
	if s.Phase == "" {
		return d.failure("NO_DRAFT", d.next())
	}
	if op == "recover" && len(args) == 0 {
		return d.recover()
	}
	if op == "show" && len(args) == 0 {
		c, err := d.content()
		if err != nil {
			return err
		}
		var b strings.Builder
		fmt.Fprintf(&b, "原文 %s\n正文 %s\n分钟 %s\n", guideJSON(c.Input), guideJSON(c.Narration), guideJSON(c.Minutes))
		for _, a := range s.Actions {
			fmt.Fprintln(&b, story.Describe(s.Projection, a))
			c.Actions = append(c.Actions, a.Payload)
		}
		return d.output(op, b.String()+d.next(), c)
	}
	if s.Phase == workspace.Committed {
		return d.failure("ALREADY_COMMITTED", d.next())
	}
	if op == "discard" && len(args) == 0 {
		next := *s
		if err := next.Discard(); err != nil {
			return d.problem(err)
		}
		if err := d.persist(next, op); err != nil {
			return err
		}
		return d.output(op, "原稿已放弃。", nil)
	}
	if s.Phase == workspace.Stale {
		return d.failure("STALE_BASE", d.next())
	}
	switch op {
	case "preview":
		if len(args) == 0 {
			return d.preview()
		}
	case "submit":
		if len(args) == 2 && args[0] == "--revision" {
			rev, err := strconv.ParseUint(args[1], 10, 64)
			if err == nil && rev == s.Revision {
				return d.submit(rev)
			}
		}
		return d.failure("REVISION_MISMATCH", "请核对 draft status 的修订号。")
	case "reply":
		if len(args) == 2 && args[1] == "--match" {
			next := *s
			next.Pending = append([]contracts.Inquiry(nil), s.Pending...)
			if err := next.Reply(args[0], "match"); err != nil {
				return d.problem(err)
			}
			if err := d.persist(next, op); err != nil {
				return err
			}
			return d.output(op, d.next(), nil)
		}
	case "input", "text", "time", "action", "patch":
		return d.edit(op, args)
	}
	return d.failure("UNKNOWN_COMMAND", localDrafthelp)
}
