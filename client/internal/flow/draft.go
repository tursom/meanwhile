package flow

import (
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"strconv"
	"strings"

	"mw/internal/api"
	"mw/internal/coerce"
	"mw/internal/gen"
	"mw/internal/render"
	"mw/internal/session"
)

func (c *cli) newID() (string, error) {
	if c.requestID != "" {
		return c.requestID, nil
	}
	var b [16]byte
	_, e := rand.Read(b[:])
	return fmt.Sprintf("%x", b), e
}

func (c *cli) newDraft(h obj) (*session.Draft, error) {
	id, err := c.newID()
	if err != nil {
		return nil, err
	}
	p := coord(h)
	return &session.Draft{
		ID: id, Status: session.Editing, Revision: json.Number(str(p["revision"])),
		Lock: str(p["lock_id"]), Instance: str(p["instance_id"]),
	}, nil
}

func (c *cli) showDraft() error {
	d := c.State.Draft
	if d == nil {
		return errors.New("无活跃草稿")
	}
	raw := obj{
		"status": d.Status, "request_id": d.ID, "instance_id": d.Instance,
		"expected_rev": d.Revision, "expected_lock_id": d.Lock,
		"commands": d.Commands(), "confirm_required": d.Confirm,
	}
	text := "【草稿】" + render.Data(raw)
	if d.Status == session.Suspended {
		raw["pending"] = d.Pending
		text += "\n" + c.tasks(d.Pending)
	}
	return c.output(raw, text)
}

func (c *cli) edit(cmd string, args []string) error {
	d := c.State.Draft
	sub := "act"
	if cmd == "draft" {
		sub = "show"
		if len(args) > 0 {
			sub, args = args[0], args[1:]
		}
	}
	if sub == "show" && len(args) == 0 {
		return c.showDraft()
	}
	if d.Locked() && !(sub == "act" && len(args) == 2 && args[1] == "--info") {
		return errors.New("草稿已锁定，请先 reply 或 recover，不得丢弃或换 ID 重交")
	}
	switch sub {
	case "new":
		if len(args) != 0 {
			return errors.New("draft new")
		}
		h, err := c.horizon("game", c.horizonBody())
		if err != nil {
			return err
		}
		c.State.Draft, err = c.newDraft(h)
		if err != nil {
			return err
		}
		c.event("draft.created", c.State.Draft, "")
		return c.showDraft()
	case "discard":
		if len(args) == 0 {
			c.event("draft.discarded", d, "")
			c.State.Draft = nil
			return c.output(obj{"discarded": true}, "已丢弃草稿")
		}
	case "preview":
		if len(args) == 0 && d != nil && len(d.Steps) > 0 && (d.Status == session.Editing || d.Status == session.Previewed) {
			return c.preview(d)
		}
	case "remove":
		if d != nil && len(args) == 1 && (d.Status == session.Editing || d.Status == session.Previewed) {
			i, err := strconv.Atoi(args[0])
			if err != nil || i < 1 || i > len(d.Steps) {
				return errors.New("步骤编号从 1 开始")
			}
			d.Steps = append(d.Steps[:i-1], d.Steps[i:]...)
			d.Confirm = false
			for _, s := range d.Steps {
				d.Confirm = d.Confirm || s.Confirm
			}
			if len(d.Steps) == 0 {
				d.Purpose = ""
			}
			d.Status = session.Editing
			d.Approval = ""
			return c.showDraft()
		}
	case "act", "add":
		if len(args) > 0 {
			return c.add(args, sub == "act")
		}
	}
	return errors.New("请核对草稿状态与用法：draft new|add OP|remove N|show|preview|discard")
}

func (c *cli) add(args []string, single bool) error {
	name, words := args[0], args[1:]
	if name == "" || name == "." || name == ".." || strings.ContainsAny(name, "/\\") {
		return errors.New("操作名无效")
	}
	h, err := c.horizon("game", c.horizonBody())
	if err != nil {
		return err
	}
	pos := coord(h)
	d := c.State.Draft
	if !single && (d == nil || d.Status != session.Editing && d.Status != session.Previewed) {
		return errors.New("请先 draft new")
	}
	if !single && !sameTarget(d, pos) {
		return errors.New("现场已变化，请重新核对并新建草稿")
	}
	// Unguided packages may omit privileged actions from a game horizon.
	// Consult only the workspace's locked summary, never a global catalog.
	perm := ""
	for _, v := range list(h["affordances"]) {
		a := dict(v)
		if a["op"] == name || a["alias"] == name {
			perm = str(a["required_perm"])
			break
		}
	}
	if perm == "" {
		studio, err := c.studio(str(pos["revision"]))
		if err != nil {
			return err
		}
		op := str(dict(dict(studio["guide"])["action_aliases"])[name])
		if op == "" {
			op = name
		}
		perm = str(dict(dict(dict(studio["ops"])["actions"])[op])["required_perm"])
	}
	purpose := route(perm)
	if purpose == "" || c.client.Tokens[purpose] == "" {
		// A guided action may expose an authorized read-only parameter
		// sheet even when its dedicated write credential is not configured.
		purpose = "game"
	}
	path := strings.Replace(gen.WorkspacesIdAffordancesOpPath, "{op}", url.PathEscape(name), 1)
	detail, err := c.call(purpose, "POST", path, obj{"branch": c.Branch, "at": pos["revision"], "expected_lock_id": pos["lock_id"], "focus": c.State.Focus})
	if err != nil {
		return err
	}
	if detail["available"] != true {
		return c.output(detail, render.Detail(detail))
	}
	purpose = route(str(detail["required_perm"]))
	if purpose == "" || str(detail["op"]) == "" {
		return errors.New("不支持的操作权限")
	}
	params := list(detail["params"])
	example := []string{"act", name}
	for _, p := range params {
		m := dict(p)
		if m["required"] == true && m["bound_value"] == nil {
			example = append(example, str(m["name"])+"=<"+str(m["type"])+">")
		}
	}
	if single && (len(words) == 1 && words[0] == "--info" || len(words) == 0 && len(example) > 2) {
		return c.output(detail, render.Detail(detail)+"\n"+c.Render.Cmd(example...))
	}
	if single && d != nil && len(d.Steps) > 1 && (d.Status == session.Editing || d.Status == session.Previewed) {
		return errors.New("已有多步草稿，请先 draft show 核对；不要用单步操作覆盖")
	}
	if c.client.Tokens[purpose] == "" {
		return fmt.Errorf("需要 %s", api.Env[purpose])
	}
	scope := str(detail["scope"])
	if len(words) >= 2 && words[0] == "--scope" {
		scope, words = words[1], words[2:]
	}
	values, err := coerce.Args(params, words, scopes(h), c.in)
	if err != nil {
		return err
	}
	if scope == "" {
		for _, v := range values {
			if dict(v)["t"] == "ref" {
				s := str(dict(dict(v)["v"])["scope"])
				if scope != "" && scope != s {
					return errors.New("多作用域请用 --scope S 指定命令作用域")
				}
				scope = s
			}
		}
	}
	if scope == "" {
		return errors.New("需要 --scope S 指定命令作用域")
	}
	if single {
		d, err = c.newDraft(h)
		if err != nil {
			return err
		}
	} else if d.Purpose != "" && d.Purpose != purpose {
		return errors.New("一个原子批次不能混用不同用途的凭据")
	}
	confirm := purpose == "author" || detail["confirm_required"] == true
	d.Steps = append(d.Steps, session.Step{Command: obj{"action": detail["op"], "scope": scope, "args": values}, Purpose: purpose, Confirm: confirm})
	d.Purpose = purpose
	d.Confirm = d.Confirm || confirm
	d.Status = session.Editing
	d.Approval = ""
	c.State.Draft = d
	if single {
		c.event("draft.created", d, "")
		return c.preview(d)
	}
	return c.showDraft()
}

func route(perm string) string {
	switch perm {
	case "write":
		return "game"
	case "author":
		return "author"
	case "approve":
		return "collab"
	}
	return ""
}

func sameTarget(d *session.Draft, p obj) bool {
	return str(p["revision"]) == d.Revision.String() && str(p["lock_id"]) == d.Lock && str(p["instance_id"]) == d.Instance
}
