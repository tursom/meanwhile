package main

import (
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
)

// Only errors past the actual write boundary carry this marker. An earlier
// login, save lookup or local author confirmation is not the write request.
type submittedError struct{ message string }

func (e *submittedError) Error() string { return e.message }

func (opt options) verifyTurn(api *apiClient, path string, body commitRequest, out io.Writer) error {
	var r result
	data, err := api.call(path, body, &r)
	if err != nil {
		return fmt.Errorf("只读核验失败，不能断定未写入，不要重交：%w", err)
	}
	if body.Regenerate != "" {
		opt.branch = body.Regenerate
	}
	view, ok := r.Rendered.(string)
	if !opt.matches(r) || !ok {
		return errors.New("未能核对原回执的目标和视图，停止，勿重交")
	}
	if opt.guide {
		view = fmt.Sprintf("【原回执 · %s / %s · #%d · 只读】\n%s\n【玩家视图】\n%s",
			guideJSON(opt.save), guideJSON(opt.branch), *r.Node, localVerified, view)
	}
	if err := opt.hostEvent(api, out, "verify", r); err != nil {
		return err
	}
	return api.output(out, opt.raw, data, view)
}

func (opt options) guidedRequest(api *apiClient, path, endpoint string, body any, args []string, out io.Writer) error {
	method := http.MethodGet
	if body != nil {
		method = http.MethodPost
	}
	info := exchangeInfo{negotiate: endpoint == "/query" || strings.HasPrefix(endpoint, "/context?") || strings.HasPrefix(endpoint, "/guide?")}
	var r guideResponse
	data, err := api.exchange(method, path+endpoint, body, &r, &info)
	if endpoint == "/turns" || endpoint == "/author/apply" {
		if !info.sent {
			return err
		}
		if err != nil {
			return &submittedError{opt.writeRecovery(info, body, err, args...)}
		}
		return opt.guideReceipt(api, out, r.result, body, info)
	}
	req := guideOperation(endpoint, body, args)
	if err != nil {
		if req.stage == "preview" || req.stage == "director" {
			return fmt.Errorf("%s\n%s", localInvalid, info.diagnostic(err))
		}
		return fmt.Errorf("【只读失败】核对原服务、身份和目标，不要切换入口。%s", info.diagnostic(err))
	}
	if !info.negotiate {
		if !opt.matches(r.result) || r.Text == nil || endpoint == "/author/preview" && !validHex(r.Approval, 64) {
			return errors.New("创世只读响应缺少有效的目标、版本或摘要，到这里先停")
		}
		text := "【创世 · 只读资料】\n" + guideJSON(*r.Text)
		if endpoint == "/author/preview" {
			text += fmt.Sprintf("\n目标 %s / %s 版本 %s approval=%s\n%s", guideJSON(opt.save), guideJSON(opt.branch), r.Version, r.Approval, localAuthor)
		}
		return api.output(out, false, nil, text)
	}
	text, err := opt.guideRead(req, r, data)
	if err != nil {
		return err
	}
	if req.stage == "context" && !req.regenerate {
		if err := opt.hostEvent(api, out, "context", r.result); err != nil {
			return err
		}
	}
	return api.output(out, false, nil, text)
}

func (info exchangeInfo) diagnostic(err error) string {
	msg := err.Error()
	if guideKey.MatchString(info.Code) {
		msg += " code=" + info.Code
	}
	if len(info.Path) != 0 {
		msg += " path=" + guideJSON(info.Path)
	}
	return msg
}

func (opt options) writeRecovery(info exchangeInfo, body any, err error, args ...string) string {
	turn, ordinary := body.(commitRequest)
	base, check := turn.Version, opt.guideCommand("history", "--limit", "3")
	if !ordinary {
		base, check = body.(*authorApply).Version, opt.guideCommand("author", "history")
	}
	if ordinary && len(args) > 0 && requestID.MatchString(opt.id) {
		verify := append([]string{"--request-id", opt.id, "verify"}, args...)
		check = localVerify + "\n" + opt.guideCommand(verify...)
	}
	msg := fmt.Sprintf("%s\n原目标 %s / %s 版本 %s", info.diagnostic(err), guideJSON(opt.save), guideJSON(opt.branch), guideJSON(base))
	switch {
	case info.Written == nil:
		if ordinary && info.Code == "version_conflict" {
			return msg + "\n" + localUnknown + "\n" + localConflict + "\n" + opt.fullRead(turn.Regenerate != "")
		}
		return msg + "\n" + localUnknown + "\n" + check
	case *info.Written:
		return msg + "\n" + localDisplay + "\n" + check
	case !ordinary:
		return msg + "\n【未写入】核对创世目标和确认权限。改稿或基线变化须重新预演并取得本批确认；不要换入口。\n" + check
	case info.Code == "preview_required":
		return msg + "\n【未写入】" + localRequired + "\n" + opt.previewCommand("-", false, turn.Regenerate != "")
	case info.Code == "version_conflict":
		return msg + "\n【未写入】" + localConflict + "\n" + opt.fullRead(turn.Regenerate != "")
	default:
		return msg + "\n【未写入】核对凭据、目标和草稿，到这里先停，不要换入口。"
	}
}

func (opt options) matches(r result) bool {
	return r.Save == opt.save && r.Branch == opt.branch && validHex(r.Version, 16) &&
		r.Node != nil && *r.Node >= 0 && r.Step != nil && *r.Step >= 0
}

func (opt options) guideReceipt(api *apiClient, out io.Writer, r result, body any, info exchangeInfo) error {
	turn, ordinary := body.(commitRequest)
	target := opt
	if turn.Regenerate != "" {
		target.branch = turn.Regenerate
	}
	if !target.matches(r) {
		return &submittedError{opt.writeRecovery(info, body, errors.New("回执目标、节点或版本无法核实"))}
	}
	label := "已提交"
	if info.replayed {
		label = "原回执 · 幂等重放"
	}
	header := fmt.Sprintf("【%s · %s / %s · #%d 步 %d · 版本 %s · request_id=%s】\n", label, guideJSON(r.Save), guideJSON(r.Branch), *r.Node, *r.Step, r.Version, guideJSON(opt.id))
	failure := func() error {
		return &submittedError{header + localDisplay}
	}
	var text strings.Builder
	text.WriteString(header)
	if info.replayed {
		fmt.Fprintln(&text, localReplayed)
	}
	if ordinary {
		view, ok := r.Rendered.(string)
		if !ok || target.hostEvent(api, out, "commit", r) != nil {
			return failure()
		}
		if !info.replayed {
			fmt.Fprintln(&text, localReceipt)
		}
		if info.replayed || turn.Regenerate != "" {
			fmt.Fprintln(&text, target.fullRead(false))
		} else {
			fmt.Fprintln(&text, localResume+":"+r.Version)
			fmt.Fprintln(&text, "仅当缺少上次现场时重读：\n"+target.fullRead(false))
		}
		text.WriteString("【玩家视图】\n")
		text.WriteString(view)
	} else {
		if r.Text == nil {
			return failure()
		}
		fmt.Fprintln(&text, guideJSON(*r.Text))
		fmt.Fprintln(&text, localApplied)
		if api.local || os.Getenv("STORY_TOKEN") != "" {
			fmt.Fprintln(&text, target.fullRead(false))
		}
	}
	// No newline normalization, not even for an empty player view.
	if err := api.output(out, true, []byte(text.String()), ""); err != nil {
		return failure()
	}
	return nil
}
