package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/http"

	"story/internal/gen"
	"story/internal/story"
	"story/internal/workspace"
)

func (d *draftSession) stale() error {
	next := d.state
	next.Reject(true)
	if err := d.save(next); err != nil {
		return err
	}
	return d.failure("STALE_BASE", d.next())
}

func (d *draftSession) preview() error {
	body, err := d.payload(false)
	if err != nil {
		return err
	}
	q := map[string]any{"command": "graph", "args": []string{"preview", "--brief"}, "structured": true, "draft": body}
	info := exchangeInfo{negotiate: true}
	var r guideResponse
	data, err := d.api.exchange(http.MethodPost, d.path+"/query", q, &r, &info)
	if err != nil {
		return d.failure("PREVIEW_FAILED", localInvalid+"\n"+info.diagnostic(err))
	}
	var report struct {
		Version  string
		Valid    *bool
		Building json.RawMessage
	}
	if json.Unmarshal(r.Data, &report) != nil || !validHex(report.Version, 16) {
		return d.failure("INVALID_PREVIEW", "无法核对预演版本。")
	}
	if report.Version != d.state.Base {
		return d.stale()
	}
	req := guideRequest{stage: "preview", file: "-"}
	var g guidePlan
	if decodeNumbers(r.Guide, &g) != nil || !g.valid(d.opt, req, r, data) || report.Valid == nil {
		return d.failure("INVALID_PREVIEW", "引导或预演不完整，停止。")
	}
	envelope, pending, err := story.BuildingReview(report.Building, d.state.Envelope, d.state.Pending)
	if err != nil {
		return d.problem(err)
	}
	if len(pending) > 0 {
		if *report.Valid || g.Status != "needs_input" || g.Topic != "building.source_match" || g.Next.Op != "preview" || g.nextCommand(d.opt, req) == "" {
			return d.failure("INVALID_PREVIEW", "来源询问与预演结果不一致。")
		}
	} else if !*report.Valid || g.Next.Op != "commit" || g.nextCommand(d.opt, req) == "" {
		d.tracePreview("blocked")
		return d.failure("PREVIEW_BLOCKED", g.Decision)
	}
	next := d.state
	if err := next.Review(envelope, pending); err != nil {
		return d.problem(err)
	}
	if err := d.save(next); err != nil {
		return err
	}
	d.tracePreview(next.Phase)
	if len(pending) > 0 {
		return d.output("preview", "只读，来源待核对。\n"+d.next(), pending)
	}
	// The model needs outcomes and any warnings, not the wire ticket.
	var effects map[string]json.RawMessage
	if err := json.Unmarshal(r.Data, &effects); err != nil {
		return err
	}
	for _, key := range []string{"building", "version", "valid"} {
		delete(effects, key)
	}
	text := "预演通过 · 尚未写入\n" + d.changeSummary(effects["outcomes"]) + guideJSON(compactEffects(effects)) + "\n"
	for _, a := range d.state.Actions {
		if a.Operation == "give" {
			text += localDraftgive + "\n"
			break
		}
	}
	for _, c := range g.Constraints {
		if c.Code != "building.ticket" {
			text += c.Text + "\n"
		}
	}
	return d.output("preview", text+g.Decision+"\n"+d.next(), effects)
}

// Summarize known outcomes only. Leave warnings, simulation and other
// top-level records intact; --json retains all fields of every outcome.
func compactEffects(effects map[string]json.RawMessage) any {
	var outcomes []map[string]json.RawMessage
	if json.Unmarshal(effects["outcomes"], &outcomes) != nil || len(outcomes) == 0 {
		return effects
	}
	for _, op := range outcomes {
		var kind string
		if json.Unmarshal(op["type"], &kind) != nil {
			continue
		}
		if kind != "building.Materialize" && kind != "building.Process" && gen.OperationAliases[kind] != "give" {
			continue
		}
		var changes []map[string]json.RawMessage
		if json.Unmarshal(op["effects"], &changes) != nil {
			continue
		}
		for _, change := range changes {
			if string(change["field"]) == `"*"` && string(change["before"]) == "null" {
				var item struct{ Name string }
				if json.Unmarshal(change["after"], &item) == nil && item.Name != "" {
					change["after"], _ = json.Marshal(item.Name)
					delete(change, "components")
				}
			}
		}
		op["effects"], _ = json.Marshal(changes)
		delete(op, "generations")
		delete(op, "params")
		var captured map[string]json.RawMessage
		if json.Unmarshal(op["captured"], &captured) == nil && string(captured["status"]) == `"success"` {
			op["status"] = captured["status"]
			delete(op, "captured")
		}
	}
	result := map[string]any{"outcomes": outcomes}
	for key, val := range effects {
		if key != "outcomes" {
			result[key] = val
		}
	}
	return result
}

func (d *draftSession) submit(rev uint64) error {
	if d.state.Phase != workspace.Reviewed {
		return d.failure("PREVIEW_REQUIRED", d.next())
	}
	payload, err := d.payload(true)
	if err != nil {
		return err
	}
	if _, hosted := d.out.(*hostOutput); hosted {
		if err := checkHostInput(commitRequest{Turn: payload}); err != nil {
			return d.failure("INPUT_MISMATCH", err.Error())
		}
	}
	// A preflight cannot replace the server's atomic version check on /turns.
	var head result
	if _, err := d.api.call(d.path+"/context?mode=full&keywords=", nil, &head); err != nil {
		return d.failure("HEAD_FAILED", err.Error())
	}
	if !d.opt.matches(head) {
		return d.failure("HEAD_FAILED", "无法确认分支头。")
	}
	if head.Version != d.state.Base {
		return d.stale()
	}
	next := d.state
	if err := next.Freeze(rev, payload); err != nil {
		return d.problem(err)
	}
	if err := d.save(next); err != nil {
		return err
	}
	return d.exchangeTurn(false)
}

func (d *draftSession) recover() error {
	if d.state.Phase == workspace.Committed {
		var receipt result
		if json.Unmarshal(d.state.Receipt, &receipt) != nil || !d.opt.matches(receipt) {
			d.traceRecovery("unresolved")
			return errors.New("原回执损坏，不要重交")
		}
		if _, ok := receipt.Rendered.(string); ok {
			d.traceRecovery("cached")
		} else {
			d.traceRecovery("unresolved")
		}
		return d.deliver(receipt, true)
	}
	if !d.state.Locked() {
		return d.failure("NO_SUBMISSION", "本稿没有待核验请求。")
	}
	return d.exchangeTurn(true)
}

func (d *draftSession) exchangeTurn(verify bool) error {
	frozen := d.state.Frozen
	request := commitRequest{RequestID: frozen.ID, Version: d.state.Base, Turn: frozen.Payload}
	path := d.path + "/turns"
	if verify {
		path += "/verify"
	} else {
		d.traceSubmit("started", false)
	}
	var r result
	var info exchangeInfo
	_, err := d.api.exchange(http.MethodPost, path, request, &r, &info)
	next := d.state
	if err != nil && !verify && (!info.sent || info.Written != nil && !*info.Written) {
		d.traceSubmit("rejected", false)
		next.Reject(info.Code == "version_conflict")
		if saveErr := d.save(next); saveErr != nil {
			return saveErr
		}
		return d.failure("NOT_WRITTEN", info.diagnostic(err)+"\n"+d.next())
	}
	_, hasView := r.Rendered.(string)
	if err != nil || !d.opt.matches(r) || !hasView {
		if verify {
			d.traceRecovery("unresolved")
		} else {
			d.traceSubmit("unknown", false)
		}
		next.Phase = workspace.Unknown
		if saveErr := d.save(next); saveErr != nil {
			return saveErr
		}
		msg := "无法确认回执。"
		if err != nil {
			msg = info.diagnostic(err)
		}
		return d.failure("SUBMIT_UNKNOWN", msg)
	}
	// Keep only the validated receipt. The original request stays frozen for verification.
	if verify {
		d.traceRecovery("verified")
	} else {
		d.traceSubmit("confirmed", info.replayed)
	}
	r.Text = nil
	receipt, err := json.Marshal(r)
	if err != nil {
		return err
	}
	if err := next.Complete(receipt); err != nil {
		return err
	}
	if err := d.save(next); err != nil {
		return fmt.Errorf("已写入；执行 draft recover，勿重交：%w", err)
	}
	return d.deliver(r, verify || info.replayed)
}

func (d *draftSession) deliver(r result, verified bool) error {
	view, ok := r.Rendered.(string)
	if !ok {
		return errors.New("视图缺失，勿重交")
	}
	op, label := "commit", "已提交"
	if verified {
		op, label = "verify", "原回执 · 未重复写入"
	}
	if err := d.opt.hostEvent(d.api, d.out, op, r); err != nil {
		return err
	}
	data := []byte(fmt.Sprintf("【%s · %s · #%d · 版本 %s】\n%s\n【玩家视图】\n%s", label, d.state.ID(), *r.Node, r.Version, localDraftview, view))
	if d.opt.raw {
		data, _ = json.Marshal(map[string]any{"op": op, "save": r.Save, "branch": r.Branch, "step": *r.Step, "node": *r.Node, "version": r.Version, "request_id": d.state.Frozen.ID, "rendered": view})
	}
	if err := d.api.output(d.out, true, data, ""); err != nil {
		return errors.New("回执展示失败，执行 draft recover，勿重交")
	}
	return nil
}
