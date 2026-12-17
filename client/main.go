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
	"slices"
	"strings"
	"unicode"
	"unicode/utf8"

	"story/internal/gen"
	"story/internal/telemetry"
)

const contextUsage = `context [关键词] [--mode full|turn|delta] [--since CURSOR] [--regenerate]（多个关键词合成一个参数）`

const usage = `用法: story [--url URL] [--save 档名] [--branch 分支] [--request-id ID] [--json|--render|--guide] [--length 本轮篇幅] 命令
  me
  ` + tokensUsage + `
  list
  look [关键词]（查看当前现场）
  draft [new|show|status|input|text|time|action|patch|preview|reply|submit|recover|discard]（draft --help）
  help [topic]（主持帮助；未指定档的 help topics 只列通用流程）
  prompts list|show|preview|explain|stats（源码工作区模板调试，需 Python）
  ` + openingUsage + `
  ` + lengthUsage + `
  ` + contextUsage + `
  commit 版本号 [文件或 -] [--regenerate 新分支名]
  verify 原版本 [同稿文件或 -] [--regenerate 原目标分支]（只读，须指定 --save --branch --request-id）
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
--guide 提供主持提示，不改变提交内容。环境变量: STORY_URL, STORY_SAVE, STORY_BRANCH；游戏使用 STORY_TOKEN，author apply 使用 STORY_AUTHOR_TOKEN，workshop 和开局使用 STORY_MANAGE_TOKEN。
未配置凭据时仅支持受信本机 single 短会话。此时 author apply 指定 --request-id 只重放，不申请确认。`

type options struct {
	base, save, branch, id string
	length                 string
	raw, render, replay    bool
	guide, explicitURL     bool
	look                   bool
	trace                  *telemetry.Trace
}

func main() {
	entry := runCLI
	if os.Getenv("STORY_HOST_PROTOCOL") == "1" {
		entry = runHosted
	}
	if err := entry(os.Args[1:], os.Stdin, os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, "story:", err)
		os.Exit(1)
	}
}

func runCLI(argv []string, in io.Reader, out io.Writer) error {
	if len(argv) > 0 && argv[0] == "v1" {
		return run(argv[1:], in, out)
	}
	return runProtocol(argv, in, out, false)
}

// Compatibility entry for existing story-host/1 integrations. Never retry a
// failed v2 command here, including when the deployment does not support v2.
func run(argv []string, in io.Reader, out io.Writer) error {
	return runProtocol(argv, in, out, true)
}

func runProtocol(argv []string, in io.Reader, out io.Writer, legacy bool) (err error) {
	trace := telemetry.Open()
	if trace != nil {
		defer func() { trace.Finish(err) }()
	}
	if len(argv) == 0 && !legacy {
		_, err = fmt.Fprintln(out, workspaceUsage)
		return err
	}
	if len(argv) == 0 {
		return options{}.startGuide(out)
	}
	opt := options{trace: trace}
	base := os.Getenv("STORY_URL")
	if base == "" {
		base = "http://127.0.0.1:8766"
		if legacy {
			base = "http://127.0.0.1:8765"
		}
	}
	fs := flag.NewFlagSet("story", flag.ContinueOnError)
	var workspace string
	if !legacy {
		fs.StringVar(&workspace, "workspace", os.Getenv("STORY_WORKSPACE"), "")
	}
	fs.SetOutput(io.Discard)
	fs.StringVar(&opt.base, "url", base, "")
	save := ""
	if legacy {
		save = os.Getenv("STORY_SAVE")
	}
	fs.StringVar(&opt.save, "save", save, "")
	fs.StringVar(&opt.branch, "branch", os.Getenv("STORY_BRANCH"), "")
	fs.StringVar(&opt.id, "request-id", "", "")
	fs.StringVar(&opt.length, "length", "", "")
	fs.BoolVar(&opt.raw, "json", false, "")
	fs.BoolVar(&opt.render, "render", false, "")
	fs.BoolVar(&opt.guide, "guide", false, "")
	err = fs.Parse(argv)
	if !legacy && (err != nil || fs.NArg() == 0) {
		if errors.Is(err, flag.ErrHelp) {
			_, err = fmt.Fprintln(out, workspaceUsage)
			return err
		}
		return errors.New(workspaceUsage)
	}
	if errors.Is(err, flag.ErrHelp) {
		if err = (options{}).startGuide(out); err != nil {
			return err
		}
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
		opt.explicitURL = opt.explicitURL || f.Name == "url"
	})
	if empty {
		return errors.New("命令行选项值不能为空")
	}
	cmd := fs.Arg(0)
	args := fs.Args()[1:]
	if !legacy {
		if workspace != "" && explicitSave && opt.save != workspace {
			return errors.New("--workspace 与 --save 冲突")
		}
		if workspace != "" {
			opt.save = workspace
		}
		return opt.workspaceCommand(cmd, args, in, out)
	}
	if cmd == "look" {
		opt.look = true
		cmd = "context"
		opt.guide = !opt.raw
		if slices.Contains(args, "--regenerate") {
			return errors.New("重新生成请用 context --regenerate")
		}
	}
	if cmd == "help" {
		opt.guide = true
	}
	if opt.guide && (opt.raw || opt.render) {
		return errors.New("--guide 和主持帮助不能与 --json 或 --render 同用")
	}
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
	if cmd == "draft" {
		if opt.id != "" || opt.length != "" {
			return errors.New("draft 自管请求 ID，不接受 --request-id 或 --length")
		}
		if len(args) == 0 || args[0] == "--help" || args[0] == "help" {
			return draftOutput(opt, out, "help", localDrafthelp, nil)
		}
	}
	if cmd == "graph" && len(args) > 0 && args[0] == "commit" {
		return errors.New(localWrongcommit)
	}
	if opt.length != "" && (cmd != "context" || opt.raw) {
		return errors.New("--length 仅用于文本 context")
	}
	if cmd == "prompts" {
		return runPrompts(args, out)
	}
	if cmd == "help" {
		if len(args) > 1 || opt.id != "" || len(args) == 1 && !guideKey.MatchString(args[0]) {
			return errors.New("用法: help [topic]")
		}
		if len(args) == 0 {
			args = []string{"topics"}
		}
		if args[0] == "topics" && opt.save == "" && opt.branch == "" {
			return opt.startGuide(out)
		}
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
	if opt.guide && (cmd == "commit" || apply) {
		defer func() {
			var sent *submittedError
			if err != nil && !errors.As(err, &sent) {
				err = fmt.Errorf("%s %w", localUnsent, err)
			}
		}()
	}
	opt.replay = apply && opt.id != ""
	if apply && (!validName(opt.save) || !validName(opt.branch)) {
		return errors.New("author apply 需要指定 --save 和 --branch")
	}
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
	creds, err := opt.credentials(cmd, apply)
	if err != nil {
		return err
	}
	api, err := newAPI(opt.base)
	if err != nil {
		return err
	}
	api.root += "/api/v1"
	for _, c := range creds {
		api.secrets = append(api.secrets, c.token)
	}
	defer api.logout()
	if err := opt.execute(api, creds, cmd, args, in, out); err != nil {
		msg := err.Error()
		if cmd == "commit" || apply {
			msg += fmt.Sprintf("\n(request_id=%q)", opt.id)
		}
		var sent *submittedError
		if errors.As(err, &sent) {
			return &submittedError{api.redact(msg)}
		}
		return errors.New(api.redact(msg))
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
	case "help":
		return "/guide?topic=" + url.QueryEscape(args[0]), nil, nil
	case "author":
		return opt.authorRequest(args, in)
	case "context":
		path, err := contextPath(args)
		return path, nil, err
	case "commit", "verify":
		body := commitRequest{RequestID: opt.id}
		if cmd == "verify" && (!requestID.MatchString(opt.id) || !validName(opt.save) || !validName(opt.branch)) {
			return "", nil, errors.New("只读 verify 需要原 --request-id、--save 和来源 --branch")
		}
		if n := len(args); n >= 3 && args[n-2] == "--regenerate" {
			if !validName(args[n-1]) || strings.HasPrefix(args[n-1], "--") {
				return "", nil, errors.New("--regenerate 需要有效的新分支名")
			}
			body.Regenerate = args[n-1]
			args = args[:n-2]
		}
		if len(args) < 1 || len(args) > 2 || strings.TrimSpace(args[0]) == "" || strings.HasPrefix(args[0], "-") ||
			(len(args) == 2 && strings.HasPrefix(args[1], "--")) {
			return "", nil, fmt.Errorf("用法: %s 版本号 [文件或 -] [--regenerate 新分支名]", cmd)
		}
		path := "-"
		if len(args) == 2 {
			path = args[1]
		}
		turn, err := readObject(path, in)
		body.Turn, body.Version = turn, args[0]
		if cmd == "verify" {
			return "/turns/verify", body, err
		}
		return "/turns", body, err
	default:
		if !gen.StoryQuery(cmd) {
			return "", nil, errors.New(usage)
		}
		body := map[string]any{"command": cmd, "args": args}
		if opt.guide {
			body["structured"] = true
		}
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
	Mode                  string  `json:"mode"`
	Version, Branch, Save string
	Node, Step            *int64
}

func (opt options) execute(api *apiClient, creds []credential, cmd string, args []string, in io.Reader, out io.Writer) error {
	switch cmd {
	case "draft":
		return opt.runDraft(api, creds, args, in, out)
	case "stories", "form", "casting", "new":
		return opt.opening(api, creds, cmd, args, in, out)
	}
	// Validate arguments and read drafts before acquiring a short session.
	var endpoint string
	var body any
	var err error
	switch cmd {
	case "workshop":
		if opt.id != "" {
			return errors.New("workshop 使用 plan_id，不支持 --request-id")
		}
		endpoint, body, err = workshopRequest(args, in)
	case "tokens":
		if opt.id != "" {
			return errors.New("tokens 不支持 --request-id")
		}
		endpoint, body, err = tokensRequest(args)
	case "me", "list":
		if len(args) != 0 || opt.id != "" {
			return fmt.Errorf("用法: story [--json] %s", cmd)
		}
	default:
		if (opt.save != "" && !validName(opt.save)) || (opt.branch != "" && !validName(opt.branch)) {
			return errors.New("无效的档名或分支名")
		}
		endpoint, body, err = opt.request(cmd, args, in)
	}
	if err != nil {
		return err
	}
	if _, hosted := out.(*hostOutput); hosted && cmd == "commit" {
		if err := checkHostInput(body.(commitRequest)); err != nil {
			return err
		}
	}
	me, err := api.authenticate(creds, cmd == "me")
	if err != nil {
		return err
	}
	switch cmd {
	case "me":
		return api.outputJSON(out, opt.raw, me)
	case "tokens":
		return api.tokens(args[0], endpoint, body, opt.raw, out)
	case "workshop":
		return api.workshop(args[0], endpoint, body, opt.raw, out)
	case "list":
		list, data, err := api.list()
		if err != nil {
			return err
		}
		if opt.guide {
			return api.output(out, false, nil, opt.guideList(list, creds))
		}
		return api.output(out, opt.raw, data, list.text())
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
	path := "/saves/" + url.PathEscape(opt.save) + "/branches/" + url.PathEscape(opt.branch)
	if apply, ok := body.(*authorApply); ok && api.local && !opt.replay {
		if err := api.confirmAuthor(path, apply); err != nil {
			return err
		}
	}
	if cmd == "verify" {
		turn := body.(commitRequest)
		err := opt.verifyTurn(api, path+endpoint, turn, out)
		if opt.trace != nil {
			status := "verified"
			if err != nil {
				status = "unresolved"
			}
			opt.traceRaw("recover.completed", rawOperations(turn.Turn), map[string]any{"request_ref": opt.trace.RequestRef(turn.RequestID), "status": status})
		}
		return err
	}
	var reply result
	var data []byte
	if opt.trace != nil && (cmd == "commit" || cmd == "graph" && previewOptions(args) >= 0) {
		data, reply, err = opt.tracedExchange(api, path+endpoint, body, args, out)
		if opt.guide {
			return err
		}
	} else if opt.guide {
		return opt.guidedRequest(api, path, endpoint, body, args, out)
	} else {
		data, err = api.call(path+endpoint, body, &reply)
	}
	if opt.replay && api.local && errors.Is(err, errConfirmationRequired) {
		return fmt.Errorf("%w：请核对原分支 author history 和在途请求；确定未提交且仍要写入时，须重新预演并取得明确同意", err)
	}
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
	if cmd == "commit" {
		if branch := body.(commitRequest).Regenerate; branch != "" {
			opt.branch = branch
		}
		if err := opt.hostEvent(api, out, cmd, reply); err != nil {
			return err
		}
	} else if cmd == "context" && !strings.Contains(endpoint, "regenerate=true") {
		if err := opt.hostEvent(api, out, cmd, reply); err != nil {
			return err
		}
	}
	return api.output(out, opt.raw, data, text)
}

func (api *apiClient) outputJSON(out io.Writer, raw bool, data []byte) error {
	var text bytes.Buffer
	if !raw {
		if err := json.Indent(&text, data, "", "  "); err != nil {
			return err
		}
	}
	return api.output(out, raw, data, text.String())
}

func (api *apiClient) output(out io.Writer, raw bool, data []byte, text string) error {
	for _, secret := range api.secrets {
		if strings.Contains(text, secret) || (raw && bytes.Contains(data, []byte(secret))) {
			return errors.New("API 响应包含认证信息，已拒绝输出")
		}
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
