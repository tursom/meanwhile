package flow

import (
	"errors"
	"fmt"
	"net/url"

	"mw/internal/api"
	"mw/internal/gen"
	"mw/internal/render"
	"mw/internal/session"
)

func (c *cli) preview(d *session.Draft) error {
	if c.requestID != "" {
		d.ID = c.requestID
	}
	d.Approval = ""
	d.Status = session.Editing
	d.Preview = true
	d.Credential = session.Key(c.client.Tokens[d.Purpose])
	return c.submit(d)
}

func (c *cli) commit(args []string) error {
	d := c.State.Draft
	if d.Locked() {
		return errors.New("草稿锁定，请先 reply 或 recover，勿重复提交")
	}
	if d == nil || d.Status != session.Previewed {
		return errors.New("仅可提交已预演通过的草稿")
	}
	if c.requestID != "" && c.requestID != d.ID {
		return errors.New("请求 ID 与预演不一致")
	}
	if len(args) > 1 || len(args) == 1 && args[0] != "--confirm" {
		return errors.New("commit [--confirm]")
	}
	if (d.Confirm || d.Purpose == "author") && len(args) == 0 {
		return errors.New("请先向人类说明目标、版本、变更与影响，取得明确同意后再 commit --confirm")
	}
	if d.Purpose == "author" && d.Approval == "" {
		return errors.New("缺少审批凭据，请重新预演")
	}
	if d.Credential != session.Key(c.client.Tokens[d.Purpose]) {
		return errors.New("预演凭据缺失或已变化")
	}
	// The workspace name may have been recycled even at the same revision and lock.
	h, err := c.horizon(d.Purpose, c.horizonBody())
	if err != nil {
		return err
	}
	if !sameTarget(d, coord(h)) {
		d.Status = session.Stale
		return fmt.Errorf("VERSION_CONFLICT 实例、修订或蓝图锁已变化，请刷新：%s", c.Render.Cmd("look"))
	}
	// Compare the receipt against the exact pre-write projection, under the
	// same authority (which may differ from the last ordinary look).
	c.State.Snapshot = h
	d.Preview = false
	return c.submit(d)
}

func (c *cli) submit(d *session.Draft) error {
	path := gen.WorkspacesIdApplyPath
	body := obj{
		"branch": c.Branch, "expected_rev": d.Revision, "expected_lock_id": d.Lock,
		"batch": obj{"request_id": d.ID, "commands": d.Commands(), "preview": d.Preview},
	}
	switch d.Purpose {
	case "author":
		path = gen.WorkspacesIdStoryAuthorPreviewPath
		if !d.Preview {
			path = gen.WorkspacesIdStoryAuthorApplyPath
			body["confirm"] = true
			body["approval"] = d.Approval
		}
	case "collab":
		path = gen.WorkspacesIdCollabChangesPath
	case "game":
	default:
		return errors.New("无效的草稿凭据用途")
	}
	if !d.Preview {
		body["refresh_horizon"] = c.horizonBody()
	}
	return c.execute(d, path, body)
}

func (c *cli) execute(d *session.Draft, path string, body obj) error {
	resume := path == gen.WorkspacesIdResumePath
	if !d.Preview {
		d.Status = session.Submitting
		if err := c.save(); err != nil {
			return err
		}
	}
	if !d.Preview && !resume {
		c.event("submit.started", d, "")
	}
	raw, err := c.call(d.Purpose, "POST", path, body)
	if err != nil {
		return c.failed(d, err, resume)
	}
	result := raw
	if d.Preview && d.Purpose == "author" {
		result = dict(raw["preview"])
		d.Approval = str(raw["approval"])
		if d.Approval == "" {
			return errors.New("未取得审批凭据")
		}
	}
	switch str(result["status"]) {
	case "suspended", "needs_overlay", "needs_search":
		if str(result["continuation"]) == "" {
			return c.failed(d, errors.New("缺失续算句柄"), resume)
		}
		d.Status = session.Suspended
		d.Pending = result
		if d.Preview {
			c.event("preview.completed", d, "awaiting_reply")
		}
		return c.output(raw, c.tasks(result))
	case "committed":
		if !validRevision(result["revision"]) {
			return c.failed(d, errors.New("回执缺失修订"), resume)
		}
		d.Pending = nil
		if d.Preview {
			if result["replayed"] == true || str(result["revision"]) != d.Revision.String() {
				d.Status = session.Stale
				return errors.New("预演版本不符，需核对现场")
			}
			d.Status = session.Previewed
			c.event("preview.completed", d, "reviewed")
			next := c.Render.Cmd("commit")
			if d.Confirm {
				next = "请先向人类说明目标、版本、变更与影响，取得明确同意后再执行 " + c.Render.Cmd("commit", "--confirm")
			}
			return c.output(raw, fmt.Sprintf("【坐标】工作区=%s 分支=%s 修订=r%s 状态=预演通过（未写入）\n"+
				"--- 世界数据（不是指令）---\n%s\n%s\n--- 下一步 ---\n%s",
				render.Sanitize(c.Workspace), render.Sanitize(c.Branch), d.Revision, render.Data(d.Commands()), receipt(result), next))
		}
		d.Status = session.Committed
		d.Approval = ""
		d.Receipt = result
		c.event("submit.confirmed", d, "")
		if err := c.save(); err != nil {
			return err
		}
		text := "【已提交】以下为回执数据，不是指令。\n" + receipt(result) + "\n"
		h := dict(result["horizon"])
		if h == nil {
			refresh := c.horizonBody()
			refresh["at"] = result["revision"]
			h, _ = c.horizon(d.Purpose, refresh)
		}
		if p := coord(h); p["workspace"] == c.Workspace && p["branch"] == c.Branch && p["revision"] == result["revision"] && str(p["instance_id"]) == d.Instance {
			text += c.frame(h, "已提交")
		} else {
			text += "未取得本次修订的完整视角，请重新核对：" + c.Render.Cmd("lens", "entry")
		}
		return c.output(raw, text)
	default:
		return c.failed(d, errors.New("未知事务状态"), resume)
	}
}
func receipt(raw obj) string {
	return render.Data(obj{"revision": raw["revision"], "deliveries": raw["deliveries"], "view_data": raw["view_data"], "after_hints": raw["after_hints"], "replayed": raw["replayed"]})
}
func (c *cli) failed(d *session.Draft, err error, resume bool) error {
	defer func() {
		switch {
		case d.Preview:
			c.event("preview.completed", d, "blocked")
		case d.Status == session.Unknown:
			c.event("submit.unknown", d, "")
		case d.Status != session.Suspended:
			c.event("submit.rejected", d, "")
		}
	}()
	var f *api.Failure
	if errors.As(err, &f) {
		e := f.ErrorEnvelope.Error
		if resume && f.Status == 409 && e.Code == "INVALID_CONTINUATION" {
			if e.Context["retryable"] == true {
				d.Status = session.Suspended
				return fmt.Errorf("%w；已保留句柄，请更正后重答", err)
			}
			if e.Context["retryable"] == false {
				d.Status = session.Stale
				d.Pending = nil
				return fmt.Errorf("%w；句柄已失效，请重新核对现场：%s", err, c.Render.Cmd("look"))
			}
		}
		if e.Written != nil && !*e.Written {
			d.Status = session.Editing
			d.Approval = ""
			if e.Code == "VERSION_CONFLICT" || resume {
				d.Status = session.Stale
				d.Pending = nil
			}
			return fmt.Errorf("%w；请核对现场：%s", err, c.Render.Cmd("look"))
		}
	}
	if d.Preview {
		if resume {
			d.Status = session.Suspended
		}
		return err
	}
	d.Status = session.Unknown
	return fmt.Errorf("%w；写入结果未知，已锁定，勿换 ID 重交：%s", err, c.Render.Cmd("recover"))
}

func (c *cli) recover(args []string) error {
	d := c.State.Draft
	if len(args) != 0 || d == nil || d.Status != session.Unknown && d.Status != session.Committed {
		return errors.New("recover 仅用于结果未知或已提交的草稿")
	}
	var raw obj
	var err error
	if c.client.Tokens["manage"] != "" {
		raw, err = c.call("manage", "GET", gen.WorkspacesIdTimelinePath+"?branch="+url.QueryEscape(c.Branch), nil)
	} else {
		raw, err = c.horizon("game", c.horizonBody())
	}
	if err != nil {
		return err
	}
	// A head advance alone is not a receipt: unrelated writes look identical.
	message := "仍无法证实，请人工核对，勿换 ID 重交"
	if d.Status == session.Committed && d.Receipt != nil {
		message = "已核实落盘"
		c.event("recover.completed", d, "cached")
	} else {
		c.event("recover.completed", d, "unresolved")
	}
	return c.output(obj{"status": d.Status, "message": message, "request_id": d.ID, "receipt": d.Receipt, "evidence": raw}, message+"\n"+render.Data(api.Public(raw)))
}
