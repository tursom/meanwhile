package main

import (
	"bytes"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/url"
	"os"
	"strings"
	"unicode"
	"unicode/utf8"
)

const contextUsage = `context [关键词] [--mode full|turn|delta] [--since CURSOR] [--regenerate]`

const usage = `用法: story [--url URL] [--save 档名] [--branch 分支] [--request-id ID] [--json|--render] [--length 本轮篇幅] 命令
  list
  ` + lengthUsage + `
  ` + contextUsage + `
  commit 版本号 [文件或 -] [--regenerate 新分支名]
  ` + authorUsage + `
  ` + workshopUsage + `
  graph preview [--file 本地路径] [--brief] [--director] [--regenerate]
  graph locate --version 版本 (--name 名称|--ref 实例|--type 类型) [--scope observed|narrator] [--scene 场景] [--cursor 游标]
  graph [--step 步数|--node 编号|--tag 标签] outcomes [--limit 数量] [--ref 实例引用 [--generation 正整数]] [--role 角色名] [--type 变换名] [--id 请求ID]
  graph [--step 步数|--node 编号|--tag 标签] parts 父实体引用
  graph [--step 步数|--node 编号|--tag 标签] memories [实例ID] [--limit 最近条数] [--relevant]
  types [--slot 档名] [--step 步数|--node 编号|--tag 标签] list|describe|dependencies|usages [限定ID]
  views [--slot 档名] [--step 步数|--node 编号|--tag 标签] [参数...]
  scene|map|cast|show|panel|player|graph|history|branches|tree|diff [参数...]
commit 和 graph preview 默认从标准输入读取回合对象；--render 仅用于 commit，显示服务端渲染的回合，不含版本行。
环境变量: STORY_URL, STORY_TOKEN, STORY_SAVE, STORY_BRANCH；author apply 使用 STORY_AUTHOR_TOKEN 或 STORY_ADMIN_TOKEN；workshop 使用 STORY_ADMIN_TOKEN`

type options struct {
	base, save, branch, id string
	length                 string
	raw, render            bool
}

func main() {
	if err := run(os.Args[1:], os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "story:", err)
		os.Exit(1)
	}
}

func run(argv []string, in io.Reader, out io.Writer) error {
	var opt options
	base := os.Getenv("STORY_URL")
	if base == "" {
		base = "http://127.0.0.1:8765"
	}
	fs := flag.NewFlagSet("story", flag.ContinueOnError)
	fs.SetOutput(io.Discard)
	fs.StringVar(&opt.base, "url", base, "")
	fs.StringVar(&opt.save, "save", os.Getenv("STORY_SAVE"), "")
	fs.StringVar(&opt.branch, "branch", os.Getenv("STORY_BRANCH"), "")
	fs.StringVar(&opt.id, "request-id", "", "")
	fs.StringVar(&opt.length, "length", "", "")
	fs.BoolVar(&opt.raw, "json", false, "")
	fs.BoolVar(&opt.render, "render", false, "")
	err := fs.Parse(argv)
	if errors.Is(err, flag.ErrHelp) {
		_, err = fmt.Fprintln(out, usage)
		return err
	}
	if err != nil || fs.NArg() == 0 {
		return errors.New(usage)
	}
	var empty, explicitSave bool
	fs.Visit(func(f *flag.Flag) {
		empty = empty || f.Value.String() == ""
		explicitSave = explicitSave || f.Name == "save"
	})
	if empty {
		return errors.New("命令行选项值不能为空")
	}
	cmd := fs.Arg(0)
	args := fs.Args()[1:]
	// The server accepts a slot only in the URL, never in query arguments.
	if (cmd == "types" || cmd == "views") && len(args) > 0 {
		if key, slot, inline := strings.Cut(args[0], "="); key == "--slot" {
			args = args[1:]
			if !inline && len(args) > 0 && !strings.HasPrefix(args[0], "--") {
				slot, args = args[0], args[1:]
			}
			if !validName(slot) || (explicitSave && opt.save != slot) {
				return errors.New("--slot 需要有效的档名，且不能与 --save 冲突")
			}
			opt.save = slot
		}
	}
	if opt.render && (cmd != "commit" || opt.raw) {
		return errors.New("--render 仅用于 commit，不能与 --json 同用")
	}
	if opt.length != "" && (cmd != "context" || opt.raw) {
		return errors.New("--length 仅用于文本 context")
	}
	if cmd == "length" {
		if opt.raw {
			return errors.New("length 不支持 --json")
		}
		return showLength(args, out)
	}
	if opt.length != "" {
		opt.length, err = lengthLabel(opt.length)
		if err != nil {
			return err
		}
	}
	apply := cmd == "author" && len(args) > 0 && args[0] == "apply"
	if (cmd == "commit" || apply) && opt.id == "" {
		var id [16]byte
		if _, err := rand.Read(id[:]); err != nil {
			return errors.New("无法生成 request_id")
		}
		opt.id = hex.EncodeToString(id[:])
	}
	if opt.id != "" && (!utf8.ValidString(opt.id) || strings.TrimSpace(opt.id) == "" || strings.IndexFunc(opt.id, unicode.IsControl) >= 0) {
		return errors.New("request_id 无效")
	}
	token := os.Getenv("STORY_TOKEN")
	if cmd == "workshop" {
		token = os.Getenv("STORY_ADMIN_TOKEN")
		if token == "" {
			return errors.New("workshop 需要 STORY_ADMIN_TOKEN")
		}
	} else if apply {
		if !validName(opt.save) || !validName(opt.branch) {
			return errors.New("author apply 需要指定 --save 和 --branch")
		}
		token, err = authorToken(token)
		if err != nil {
			return err
		}
	}
	if err := opt.execute(cmd, args, token, in, out); err != nil {
		msg := err.Error()
		if cmd == "commit" || apply {
			msg += fmt.Sprintf(" (request_id=%q)", opt.id)
		}
		if token != "" {
			msg = strings.ReplaceAll(msg, token, "[redacted]")
		}
		return errors.New(msg)
	}
	return nil
}

func validName(s string) bool {
	return s != "" && s != "." && s != ".." && strings.TrimSpace(s) == s &&
		utf8.ValidString(s) && !strings.ContainsAny(s, `/\`) && strings.IndexFunc(s, unicode.IsControl) < 0
}

func readObject(path string, in io.Reader) (json.RawMessage, error) {
	if path != "-" {
		f, err := os.Open(path)
		if err != nil {
			return nil, fmt.Errorf("无法打开 JSON 文件: %w", err)
		}
		defer f.Close()
		in = f
	}
	data, err := readLimited(in, 16<<20)
	if err != nil {
		return nil, fmt.Errorf("读取 JSON: %w", err)
	}
	// Windows PowerShell can prepend a BOM when writing UTF-8 files.
	data = bytes.TrimPrefix(data, []byte("\uFEFF"))
	data = bytes.Trim(data, " \r\n\t")
	if len(data) == 0 || data[0] != '{' || !utf8.Valid(data) || !json.Valid(data) {
		return nil, errors.New("输入必须是单个 UTF-8 JSON 对象")
	}
	return data, nil
}

func contextPath(args []string) (string, error) {
	q := url.Values{"keywords": {""}}
	if len(args) > 0 && !strings.HasPrefix(args[0], "--") {
		q.Set("keywords", args[0])
		args = args[1:]
	}
	for len(args) > 0 {
		key, value, inline := strings.Cut(args[0], "=")
		args = args[1:]
		switch key {
		case "--regenerate":
			if inline || q.Has("regenerate") {
				return "", errors.New("用法: " + contextUsage)
			}
			q.Set("regenerate", "true")
		case "--mode", "--since":
			if !inline && len(args) > 0 && !strings.HasPrefix(args[0], "--") {
				value, args = args[0], args[1:]
			}
			name := key[2:]
			if q.Has(name) || strings.TrimSpace(value) == "" {
				return "", fmt.Errorf("%s 需要一个非空值且只能指定一次", key)
			}
			if name == "mode" && value != "full" && value != "turn" && value != "delta" {
				return "", errors.New("--mode 仅支持 full、turn 或 delta")
			}
			q.Set(name, value)
		default:
			return "", errors.New("用法: " + contextUsage)
		}
	}
	return "/context?" + q.Encode(), nil
}

type commitRequest struct {
	RequestID  string          `json:"request_id"`
	Version    string          `json:"version"`
	Turn       json.RawMessage `json:"turn"`
	Regenerate string          `json:"regenerate,omitempty"`
}

func (opt options) request(cmd string, args []string, in io.Reader) (string, any, error) {
	switch cmd {
	case "author":
		return opt.authorRequest(args, in)
	case "context":
		path, err := contextPath(args)
		return path, nil, err
	case "commit":
		body := commitRequest{RequestID: opt.id}
		if n := len(args); n >= 3 && args[n-2] == "--regenerate" {
			if !validName(args[n-1]) || strings.HasPrefix(args[n-1], "--") {
				return "", nil, errors.New("--regenerate 需要有效的新分支名")
			}
			body.Regenerate = args[n-1]
			args = args[:n-2]
		}
		if len(args) < 1 || len(args) > 2 || strings.TrimSpace(args[0]) == "" || strings.HasPrefix(args[0], "-") ||
			(len(args) == 2 && strings.HasPrefix(args[1], "--")) {
			return "", nil, errors.New("用法: commit 版本号 [文件或 -] [--regenerate 新分支名]")
		}
		path := "-"
		if len(args) == 2 {
			path = args[1]
		}
		turn, err := readObject(path, in)
		body.Turn, body.Version = turn, args[0]
		return "/turns", body, err
	case "scene", "map", "cast", "show", "panel", "player", "graph", "types", "views", "history", "branches", "tree", "diff":
		body := map[string]any{"command": cmd, "args": args}
		if cmd == "graph" {
			if start := previewOptions(args); start >= 0 {
				forward, path, err := previewFile(args, start)
				if err != nil {
					return "", nil, err
				}
				draft, err := readObject(path, in)
				body["args"], body["draft"] = forward, draft
				return "/query", body, err
			}
		}
		return "/query", body, nil
	default:
		return "", nil, errors.New(usage)
	}
}

// Skip graph's node selector, but don't treat e.g. `memories preview` as a draft.
func previewOptions(args []string) int {
	i := 0
	if len(args) > 0 {
		key, _, inline := strings.Cut(args[0], "=")
		switch key {
		case "--node", "--step", "--tag":
			i++
			if !inline {
				i++
			}
		}
	}
	if i < len(args) && args[i] == "preview" {
		return i + 1
	}
	return -1
}

func previewFile(args []string, start int) ([]string, string, error) {
	var path string
	forward := args[:start:start]
	for i := start; i < len(args); i++ {
		key, value, inline := strings.Cut(args[i], "=")
		if key != "--file" {
			forward = append(forward, args[i])
			continue
		}
		if !inline && i+1 < len(args) && !strings.HasPrefix(args[i+1], "--") {
			i++
			value = args[i]
		}
		if path != "" || value == "" {
			return nil, "", errors.New("--file 需要本地路径且只能指定一次")
		}
		path = value
	}
	if path == "" {
		path = "-"
	}
	return forward, path, nil
}

type result struct {
	Text                  *string `json:"text"`
	NarrationHint         string  `json:"narration_hint"`
	Approval              string  `json:"approval"`
	Rendered              any     `json:"rendered"`
	Version, Branch, Save string
	Node, Step            *int64
}

func (opt options) execute(cmd string, args []string, token string, in io.Reader, out io.Writer) error {
	api, err := newAPI(opt.base, token)
	if err != nil {
		return err
	}
	if cmd == "workshop" {
		if opt.id != "" {
			return errors.New("workshop 使用 plan_id，不支持 --request-id")
		}
		return api.workshop(args, opt.raw, in, out)
	}
	if cmd == "list" {
		if len(args) != 0 {
			return errors.New("用法: story [--json] list")
		}
		list, data, err := api.list()
		if err != nil {
			return err
		}
		return api.output(out, opt.raw, data, list.text())
	}
	endpoint, body, err := opt.request(cmd, args, in)
	if err != nil {
		return err
	}
	if opt.save == "" {
		list, _, err := api.list()
		if err != nil {
			return err
		}
		current, err := list.current()
		if err != nil {
			return err
		}
		opt.save = current.Name
		if opt.branch == "" {
			opt.branch = current.Branch
		}
	} else if opt.branch == "" {
		opt.branch = "main"
	}
	if !validName(opt.save) || !validName(opt.branch) {
		return errors.New("无效的档名或分支名")
	}
	path := "/saves/" + url.PathEscape(opt.save) + "/branches/" + url.PathEscape(opt.branch)
	var reply result
	data, err := api.call(path+endpoint, body, &reply)
	if err != nil {
		return err
	}
	if reply.Text == nil || (endpoint != "/query" && (reply.Version == "" || reply.Node == nil ||
		reply.Step == nil || reply.Branch == "" || reply.Save == "")) {
		return errors.New("API 响应缺少必需字段")
	}
	if cmd == "author" && (reply.Save != opt.save || reply.Branch != opt.branch || !validHex(reply.Version, 16) ||
		(endpoint == "/author/preview" && !validHex(reply.Approval, 64))) {
		return errors.New("创世响应的存档、分支、版本或 approval 无效，请核对存档")
	}
	text := *reply.Text
	if cmd == "context" && !opt.raw {
		if reply.NarrationHint == "" && opt.length == "" {
			opt.length, err = narrationLength(nil)
			if err != nil {
				return err
			}
		} else if reply.NarrationHint != "" && opt.length != "" {
			text = strings.Replace(text, "\n"+reply.NarrationHint+"\n", "\n", 1)
		}
		if opt.length != "" && opt.length != "自动" {
			header, rest, _ := strings.Cut(text, "\n")
			text = header + "\n【正文篇幅】" + opt.length + "，不含状态栏；只展开当前互动，不代玩家行动。\n" + rest
		}
	}
	if opt.render {
		var ok bool
		text, ok = reply.Rendered.(string)
		if !ok {
			return errors.New("回合已提交，但响应缺少有效的 rendered 字符串，请核对存档，勿重试")
		}
	}
	return api.output(out, opt.raw, data, text)
}

func (api *apiClient) output(out io.Writer, raw bool, data []byte, text string) error {
	if token := api.token; token != "" && (strings.Contains(text, token) ||
		(raw && bytes.Contains(data, []byte("Bearer "+token)))) {
		return errors.New("API 响应包含认证信息，已拒绝输出")
	}
	if raw {
		_, err := out.Write(data)
		return err
	}
	if text != "" && !strings.HasSuffix(text, "\n") {
		text += "\n"
	}
	_, err := io.WriteString(out, text)
	return err
}
