package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"unicode"
	"unicode/utf8"

	"story/internal/gen"
)

const workspaceUsage = `Meanwhile v2 · story [--url URL] [--workspace ID] [--branch BRANCH] [--request-id ID] [--json] COMMAND [FILE|-]
  me / list / packs / stories / show / studio / timeline
  create / branches / fork / tag / undo / copy / archive / restore / delete
  apply / query / resume / context / turn / verify
  author-preview / author-apply  创世遇到屏障即终止，调整草稿后重新预演
  change / review / impact / search / collab-resume
  apply --help / query --help   查看构建时蓝图操作和参数
  prompts / length              本地工具
请求体从单个 JSON 文件或标准输入读取。版本、命令与审批以当前工作区为准。
删除整个工作区前用 show 核对所有分支，提交同次读取的 expected_rev、delete_token 与 confirm=true。
服务地址 STORY_URL，默认 http://127.0.0.1:8766。凭据按用途使用 STORY_TOKEN、STORY_MANAGE_TOKEN、STORY_AUTHOR_TOKEN、STORY_COLLAB_TOKEN。`

type endpoint struct{ method, path, env string }

const (
	gameToken   = "STORY_TOKEN"
	manageToken = "STORY_MANAGE_TOKEN"
	authorToken = "STORY_AUTHOR_TOKEN"
	collabToken = "STORY_COLLAB_TOKEN"
)

var endpoints = map[string]endpoint{
	"me":             {http.MethodGet, gen.MePath, gameToken},
	"list":           {http.MethodGet, gen.WorkspacesPath, manageToken},
	"packs":          {http.MethodGet, gen.LibraryPacksPath, manageToken},
	"stories":        {http.MethodGet, gen.StoriesPath, manageToken},
	"show":           {http.MethodGet, gen.WorkspacesIdPath, manageToken},
	"studio":         {http.MethodGet, gen.WorkspacesIdStudioPath, manageToken},
	"timeline":       {http.MethodGet, gen.WorkspacesIdTimelinePath, manageToken},
	"create":         {http.MethodPost, gen.WorkspacesPath, manageToken},
	"branches":       {http.MethodPost, gen.WorkspacesIdBranchesPath, manageToken},
	"fork":           {http.MethodPost, gen.WorkspacesIdForkPath, manageToken},
	"tag":            {http.MethodPost, gen.WorkspacesIdTagPath, manageToken},
	"undo":           {http.MethodPost, gen.WorkspacesIdUndoPath, manageToken},
	"copy":           {http.MethodPost, gen.WorkspacesIdCopyPath, manageToken},
	"archive":        {http.MethodPost, gen.WorkspacesIdArchivePath, manageToken},
	"restore":        {http.MethodPost, gen.WorkspacesIdRestorePath, manageToken},
	"delete":         {http.MethodDelete, gen.WorkspacesIdPath, manageToken},
	"apply":          {http.MethodPost, gen.WorkspacesIdApplyPath, gameToken},
	"query":          {http.MethodPost, gen.WorkspacesIdQueryPath, gameToken},
	"resume":         {http.MethodPost, gen.WorkspacesIdResumePath, gameToken},
	"context":        {http.MethodPost, gen.WorkspacesIdStoryContextPath, gameToken},
	"turn":           {http.MethodPost, gen.WorkspacesIdStoryTurnsPath, gameToken},
	"verify":         {http.MethodPost, gen.WorkspacesIdStoryTurnsVerifyPath, gameToken},
	"author-preview": {http.MethodPost, gen.WorkspacesIdStoryAuthorPreviewPath, authorToken},
	"author-apply":   {http.MethodPost, gen.WorkspacesIdStoryAuthorApplyPath, authorToken},
	"change":         {http.MethodPost, gen.WorkspacesIdCollabChangesPath, collabToken},
	"review":         {http.MethodPost, gen.WorkspacesIdCollabReviewsPath, collabToken},
	"impact":         {http.MethodPost, gen.WorkspacesIdCollabImpactPath, collabToken},
	"search":         {http.MethodPost, gen.WorkspacesIdCollabSearchPath, collabToken},
	"collab-resume":  {http.MethodPost, gen.WorkspacesIdResumePath, collabToken},
}

// Decoding through float64 could change a revision, a VM integer or an approval digest.
type object map[string]json.RawMessage

func setString(body object, key, value string) error {
	if current, ok := body[key]; ok {
		var text string
		if json.Unmarshal(current, &text) != nil || text != value {
			return fmt.Errorf("命令行与请求中的 %s 不一致", key)
		}
	}
	body[key], _ = json.Marshal(value)
	return nil
}

func (opt options) executionBody(cmd string, args []string, in io.Reader) (object, error) {
	file := "-"
	if len(args) == 1 {
		file = args[0]
	}
	data, err := readObject(file, in)
	if err != nil {
		return nil, err
	}
	var body object
	if json.Unmarshal(data, &body) != nil || body["token"] != nil {
		return nil, errors.New("请求不能包含 token，请使用对应的环境变量")
	}
	if cmd == "create" {
		if err := setString(body, "id", opt.save); err != nil {
			return nil, err
		}
	} else if opt.branch != "" && endpoints[cmd].path != gen.WorkspacesIdResumePath {
		if err := setString(body, "branch", opt.branch); err != nil {
			return nil, err
		}
	}
	if opt.id != "" {
		var batch object
		if json.Unmarshal(body["batch"], &batch) != nil || batch == nil {
			return nil, errors.New("--request-id 需要 batch 对象")
		}
		if err := setString(batch, "request_id", opt.id); err != nil {
			return nil, err
		}
		body["batch"], _ = json.Marshal(batch)
	}
	if cmd == "author-apply" {
		var approval string
		if string(body["confirm"]) != "true" || json.Unmarshal(body["approval"], &approval) != nil || strings.TrimSpace(approval) == "" {
			return nil, errors.New("创世必须提交获批原稿、approval 与 confirm=true")
		}
	}
	if cmd == "delete" {
		var revision *uint64
		var token string
		if string(body["confirm"]) != "true" || json.Unmarshal(body["expected_rev"], &revision) != nil || revision == nil ||
			json.Unmarshal(body["delete_token"], &token) != nil || strings.TrimSpace(token) == "" {
			return nil, errors.New("删除工作区需要核对 show 返回的所有分支，提交 expected_rev、delete_token 与 confirm=true")
		}
	}
	return body, nil
}

func (opt options) workspaceCommand(cmd string, args []string, in io.Reader, out io.Writer) error {
	switch cmd {
	case "author-resume":
		return errors.New("INVALID_CONTINUATION · 创世操作无法续算，请调整草稿后重新预演")
	case "prompts":
		return runPrompts(args, out)
	case "length":
		return showLength(args, out)
	case "help":
		_, err := fmt.Fprintln(out, workspaceUsage)
		return err
	}
	if len(args) == 1 && args[0] == "--help" {
		switch cmd {
		case "apply":
			return json.NewEncoder(out).Encode(gen.Actions)
		case "query":
			return json.NewEncoder(out).Encode(gen.Queries)
		default:
			_, err := fmt.Fprintln(out, workspaceUsage)
			return err
		}
	}
	op, ok := endpoints[cmd]
	if !ok || len(args) > 1 || opt.guide || opt.render || opt.length != "" ||
		(op.method == http.MethodGet && (len(args) > 0 || opt.id != "")) {
		return errors.New(workspaceUsage)
	}
	if (strings.Contains(op.path, "{id}") || cmd == "create") && !validName(opt.save) || opt.branch != "" && !validName(opt.branch) {
		return errors.New("请指定有效的 --workspace 和分支名")
	}
	if opt.id != "" && (!utf8.ValidString(opt.id) || strings.TrimSpace(opt.id) == "" || strings.IndexFunc(opt.id, unicode.IsControl) >= 0) {
		return errors.New("request_id 无效")
	}
	api, err := newAPI(opt.base)
	if err != nil {
		return err
	}
	if _, set := os.LookupEnv("STORY_ADMIN_TOKEN"); set {
		return errors.New("STORY_ADMIN_TOKEN 已停用")
	}
	for _, env := range []string{gameToken, manageToken, authorToken, collabToken} {
		if token, set := os.LookupEnv(env); set {
			if !validToken(token) {
				return fmt.Errorf("%s 无效", env)
			}
			for _, other := range api.secrets {
				if other == token {
					return errors.New("不同用途需要独立令牌")
				}
			}
			api.secrets = append(api.secrets, token)
			if env == op.env || cmd == "me" && api.token == "" {
				api.token = token
			}
		}
	}
	if api.token == "" {
		return fmt.Errorf("%s 需要 %s", cmd, op.env)
	}
	path := strings.Replace(op.path, "{id}", url.PathEscape(opt.save), 1)
	var body any
	if op.method != http.MethodGet {
		body, err = opt.executionBody(cmd, args, in)
		if err != nil {
			return err
		}
	} else if cmd == "timeline" && opt.branch != "" {
		path += "?branch=" + url.QueryEscape(opt.branch)
	}
	var result struct {
		Status string `json:"status"`
	}
	data, err := api.do(op.method, path, body, &result)
	if err != nil {
		return errors.New(api.redact(err.Error()))
	}
	var valid = true
	switch cmd {
	case "apply", "turn", "verify", "change", "review":
		valid = gen.ApplyStatus(result.Status)
	case "author-apply":
		valid = result.Status == "committed"
	case "author-preview":
		var expected *uint64
		var trial struct {
			Preview struct {
				Status       string            `json:"status"`
				Continuation json.RawMessage   `json:"continuation"`
				Revision     *uint64           `json:"revision"`
				Replayed     *bool             `json:"replayed"`
				Deliveries   []json.RawMessage `json:"deliveries"`
				ViewData     object            `json:"view_data"`
			} `json:"preview"`
			Approval string `json:"approval"`
		}
		if json.Unmarshal(body.(object)["expected_rev"], &expected) != nil || expected == nil ||
			json.Unmarshal(data, &trial) != nil || trial.Preview.Status != "committed" ||
			trial.Preview.Revision == nil || *trial.Preview.Revision != *expected ||
			trial.Preview.Replayed == nil || *trial.Preview.Replayed || trial.Preview.Deliveries == nil || trial.Preview.ViewData == nil ||
			trial.Preview.Continuation != nil || strings.TrimSpace(trial.Approval) == "" {
			return errors.New("创世预演未完整获批，无法续算或应用，请核对草稿后重新预演")
		}
	case "query", "context", "impact", "search":
		valid = gen.QueryStatus(result.Status)
	case "resume", "collab-resume":
		valid = gen.ApplyStatus(result.Status) || gen.QueryStatus(result.Status)
	}
	if !valid {
		return errors.New("无法识别执行结果，请核对工作区，勿自动重试")
	}
	return api.outputJSON(out, opt.raw, data)
}
