package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/url"
	"strings"

	"story/internal/gen"
)

func executionPath(cmd string) string {
	switch cmd {
	case "apply":
		return gen.WorkspacesIdApplyPath
	case "query":
		return gen.WorkspacesIdQueryPath
	case "resume":
		return gen.WorkspacesIdResumePath
	}
	return ""
}

// Keep values as JSON. Decoding a revision or a VM integer through float64
// would silently change the request (and its idempotency digest).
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
	if !validName(opt.save) || opt.branch != "" && !validName(opt.branch) {
		return nil, errors.New("请指定有效的 --workspace 和分支名")
	}
	if len(args) > 1 || opt.guide || cmd != "apply" && opt.id != "" {
		return nil, fmt.Errorf("用法: story --workspace ID %s [文件或 -]", cmd)
	}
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
		return nil, errors.New("请求不能包含 token，请使用 STORY_TOKEN")
	}
	if opt.branch != "" && cmd != "resume" {
		if err := setString(body, "branch", opt.branch); err != nil {
			return nil, err
		}
	}
	if opt.id != "" {
		var batch object
		if json.Unmarshal(body["batch"], &batch) != nil || batch == nil {
			return nil, errors.New("apply 需要 batch 对象")
		}
		if err := setString(batch, "request_id", opt.id); err != nil {
			return nil, err
		}
		body["batch"], _ = json.Marshal(batch)
	}
	return body, nil
}

func (opt options) executeV2(api *apiClient, creds []credential, cmd, path string, args []string, in io.Reader, out io.Writer) error {
	if len(args) == 1 && args[0] == "--help" {
		var ops map[string]gen.Operation
		switch cmd {
		case "apply":
			ops = gen.Actions
		case "query":
			ops = gen.Queries
		default:
			_, err := fmt.Fprintln(out, "resume 读取 continuation 与 payload，使用挂起请求的工作区和凭据。")
			return err
		}
		return json.NewEncoder(out).Encode(ops)
	}
	body, err := opt.executionBody(cmd, args, in)
	if err != nil {
		return err
	}
	if len(creds) == 0 {
		return errors.New("v2 工作区请求需要 STORY_TOKEN")
	}
	// Credentials are never combined. Only the selected game token goes to v2.
	api.root, api.token = api.base, creds[0].token
	var result struct {
		Status string `json:"status"`
	}
	data, err := api.do("POST", strings.Replace(path, "{id}", url.PathEscape(opt.save), 1), body, &result)
	if err != nil {
		return err
	}
	if !(gen.ApplyStatus(result.Status) && cmd != "query" || gen.QueryStatus(result.Status) && cmd != "apply") {
		return errors.New("无法识别执行结果，请核对工作区，勿自动重试")
	}
	return api.outputJSON(out, opt.raw, data)
}
