package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"io"
	"net/url"
	"regexp"
	"strings"
)

const workshopUsage = `workshop profiles
  workshop search 源别名 [关键词] [--cursor 游标]
  workshop plan install 组合ID 源别名 作者/包ID@版本...（完整目标根列表）
  workshop plan rollback|remove 组合ID
  workshop plan [JSON文件或 -]
  workshop apply 计划UUID
  workshop publish-preview [JSON文件或 -]
  workshop publish-confirm 计划UUID
  workshop operation 计划UUID`

var (
	workshopUsageErr = errors.New("用法: " + workshopUsage)
	planID           = regexp.MustCompile(`(?i)^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)
	rootPackage      = regexp.MustCompile(`^[a-z][a-z0-9_]{0,63}/[a-z][a-z0-9_]{0,63}@(0|[1-9][0-9]*)(\.(0|[1-9][0-9]*)){2}$`)
)

type workshopPlan struct {
	Action  string   `json:"action"`
	Profile string   `json:"profile_id"`
	Source  string   `json:"source,omitempty"`
	Roots   []string `json:"roots,omitempty"`
}

type publishPreview struct {
	Source      string            `json:"source"`
	Namespace   string            `json:"namespace"`
	ID          string            `json:"id"`
	License     string            `json:"license"`
	Rating      string            `json:"rating"`
	Description *string           `json:"description"`
	Bindings    map[string]string `json:"bindings,omitempty"`
}

func workshopInput(args []string, in io.Reader, dst any) error {
	path := "-"
	if len(args) > 1 || (len(args) == 1 && (args[0] == "" || strings.HasPrefix(args[0], "--"))) {
		return workshopUsageErr
	}
	if len(args) == 1 {
		path = args[0]
	}
	data, err := readObject(path, in)
	if err != nil {
		return err
	}
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.DisallowUnknownFields()
	return dec.Decode(dst)
}

func parsePlan(args []string, in io.Reader) (workshopPlan, error) {
	var p workshopPlan
	switch {
	case len(args) > 0 && args[0] == "install":
		if len(args) < 4 {
			return p, workshopUsageErr
		}
		p = workshopPlan{Action: args[0], Profile: args[1], Source: args[2], Roots: args[3:]}
	case len(args) > 0 && (args[0] == "rollback" || args[0] == "remove"):
		if len(args) != 2 {
			return p, workshopUsageErr
		}
		p = workshopPlan{Action: args[0], Profile: args[1]}
	default:
		if err := workshopInput(args, in, &p); err != nil {
			return p, err
		}
	}
	if !validName(p.Profile) || strings.HasPrefix(p.Profile, "--") {
		return p, errors.New("plan 需要有效的 profile_id")
	}
	switch p.Action {
	case "install":
		if !validName(p.Source) || strings.HasPrefix(p.Source, "--") || len(p.Roots) == 0 {
			return p, errors.New("install 需要源别名和完整目标根列表")
		}
		for _, root := range p.Roots {
			if !rootPackage.MatchString(root) {
				return p, errors.New("根包格式应为 作者/包ID@版本，例如 alice/magic@1.0.0")
			}
		}
	case "rollback", "remove":
		if p.Source != "" || p.Roots != nil {
			return p, errors.New("rollback 和 remove 只需 action 和 profile_id")
		}
	default:
		return p, workshopUsageErr
	}
	return p, nil
}

func workshopRequest(args []string, in io.Reader) (string, any, error) {
	if len(args) == 0 {
		return "", nil, workshopUsageErr
	}
	cmd, args := args[0], args[1:]
	switch cmd {
	case "profiles":
		if len(args) == 0 {
			return "/profiles", nil, nil
		}
	case "search":
		if len(args) == 0 || !validName(args[0]) || strings.HasPrefix(args[0], "--") {
			return "", nil, workshopUsageErr
		}
		source, args := args[0], args[1:]
		var q string
		if len(args) > 0 && !strings.HasPrefix(args[0], "--") {
			q, args = args[0], args[1:]
		}
		fs := flag.NewFlagSet("workshop search", flag.ContinueOnError)
		fs.SetOutput(io.Discard)
		cursor := fs.String("cursor", "", "")
		if fs.Parse(args) != nil || fs.NArg() != 0 {
			return "", nil, workshopUsageErr
		}
		params := url.Values{"source": {source}, "q": {q}, "cursor": {*cursor}}
		return "/search?" + params.Encode(), nil, nil
	case "plan":
		p, err := parsePlan(args, in)
		return "/plans", p, err
	case "publish-preview":
		var p publishPreview
		if err := workshopInput(args, in, &p); err != nil {
			return "", nil, err
		}
		if !validName(p.Source) || !validName(p.Namespace) || !validName(p.ID) || strings.TrimSpace(p.License) == "" || p.Description == nil {
			return "", nil, errors.New("publish-preview 需要 source、namespace、id、license 和 description")
		}
		if p.Rating != "general" && p.Rating != "teen" && p.Rating != "mature" {
			return "", nil, errors.New("rating 仅支持 general、teen 或 mature")
		}
		for id, author := range p.Bindings {
			if !validName(id) || !validName(author) {
				return "", nil, errors.New("bindings 应为包 ID 到作者的映射")
			}
		}
		return "/publish/preview", p, nil
	case "apply", "publish-confirm", "operation":
		if len(args) != 1 || !planID.MatchString(args[0]) {
			return "", nil, errors.New("需要一个标准 UUID 格式的 plan_id")
		}
		switch cmd {
		case "apply":
			return "/plans/" + args[0] + "/apply", struct{}{}, nil
		case "publish-confirm":
			return "/publish/" + args[0] + "/confirm", struct{}{}, nil
		default:
			return "/operations/" + args[0], nil, nil
		}
	}
	return "", nil, workshopUsageErr
}

func checkWorkshopReply(cmd string, reply json.RawMessage) error {
	if reply[0] != '{' && reply[0] != '[' {
		return errors.New("工坊响应应为 JSON 对象或数组")
	}
	if cmd != "plan" && cmd != "publish-preview" {
		return nil
	}
	var preview struct {
		PlanID   string `json:"plan_id"`
		Raw      string `json:"raw"`
		Version  string `json:"version"`
		Requires map[string]struct {
			Namespace, Version, SHA256 string
		} `json:"requires"`
	}
	if json.Unmarshal(reply, &preview) != nil || !planID.MatchString(preview.PlanID) {
		return errors.New("工坊预览响应格式错误或缺少有效的 plan_id")
	}
	if cmd == "plan" {
		return nil
	}
	if preview.Raw == "" || preview.Version == "" || preview.Requires == nil {
		return errors.New("发布预览缺少原文、版本或依赖信息")
	}
	for _, dep := range preview.Requires {
		if dep.Namespace == "" || dep.Version == "" || !validHex(dep.SHA256, 64) {
			return errors.New("发布预览的依赖信息不完整或摘要无效")
		}
	}
	return nil
}

func (api *apiClient) workshop(args []string, raw bool, in io.Reader, out io.Writer) error {
	path, body, err := workshopRequest(args, in)
	if err != nil {
		return err
	}
	var reply json.RawMessage
	data, err := api.call("/workshop"+path, body, &reply)
	if err != nil {
		return err
	}
	if err := checkWorkshopReply(args[0], reply); err != nil {
		return err
	}
	// Keep the full preview, including raw package text, dependency hashes and extra fields.
	var text bytes.Buffer
	if !raw {
		if err := json.Indent(&text, reply, "", "  "); err != nil {
			return err
		}
	}
	return api.output(out, raw, data, text.String())
}
