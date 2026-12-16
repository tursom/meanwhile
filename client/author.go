package main

import (
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"regexp"
	"strings"
)

const authorUsage = `author preview [文件或 -]
  author apply 版本号 --approval 确认摘要 [文件或 -]（须指定 --save 和 --branch）
  author history [--limit 1到100]`

var requestID = regexp.MustCompile(`^[A-Za-z0-9_.:-]{1,128}$`)

type authorApply struct {
	Approval     string          `json:"approval"`
	Draft        json.RawMessage `json:"draft"`
	RequestID    string          `json:"request_id"`
	Version      string          `json:"version"`
	Confirmation string          `json:"confirmation,omitempty"`
}

func (api *apiClient) confirmAuthor(path string, body *authorApply) error {
	request := struct {
		authorApply
		Confirm bool `json:"confirm"`
	}{*body, true}
	var reply struct{ Confirmation string }
	if _, err := api.call(path+"/author/confirm", request, &reply); err != nil {
		return err
	}
	if !validToken(reply.Confirmation) {
		return errors.New("创世确认响应缺少有效的 confirmation")
	}
	api.secrets = append(api.secrets, reply.Confirmation)
	body.Confirmation = reply.Confirmation
	return nil
}

func confirmationRequired(fields map[string]json.RawMessage) bool {
	for _, key := range []string{"code", "detail", "error", "message"} {
		var code string
		var detail struct{ Code string }
		if json.Unmarshal(fields[key], &code) == nil && code == "confirmation_required" ||
			json.Unmarshal(fields[key], &detail) == nil && detail.Code == "confirmation_required" {
			return true
		}
	}
	return false
}

func validHex(value string, size int) bool {
	return len(value) == size && strings.Trim(value, "0123456789abcdef") == ""
}

func (opt options) authorRequest(args []string, in io.Reader) (string, any, error) {
	usageErr := errors.New("用法: " + authorUsage)
	if len(args) == 0 || (args[0] != "apply" && opt.id != "") {
		return "", nil, usageErr
	}
	action, args := args[0], args[1:]
	var apply authorApply
	switch action {
	case "history":
		fs := flag.NewFlagSet("author history", flag.ContinueOnError)
		fs.SetOutput(io.Discard)
		limit := fs.Int("limit", 20, "")
		if fs.Parse(args) != nil || fs.NArg() != 0 || *limit < 1 || *limit > 100 {
			return "", nil, usageErr
		}
		return fmt.Sprintf("/author/history?limit=%d", *limit), nil, nil
	case "apply":
		if len(args) < 3 || !validHex(args[0], 16) || args[1] != "--approval" || !validHex(args[2], 64) {
			return "", nil, usageErr
		}
		if !requestID.MatchString(opt.id) {
			return "", nil, errors.New("request_id 无效")
		}
		apply.Version, apply.Approval, apply.RequestID = args[0], args[2], opt.id
		args = args[3:]
	case "preview":
	default:
		return "", nil, usageErr
	}
	path := "-"
	if len(args) > 1 || (len(args) == 1 && (args[0] == "" || strings.HasPrefix(args[0], "--"))) {
		return "", nil, usageErr
	}
	if len(args) == 1 {
		path = args[0]
	}
	draft, err := readObject(path, in)
	if action == "apply" {
		apply.Draft = draft
		return "/author/apply", &apply, err
	}
	return "/author/preview", map[string]any{"draft": draft}, err
}
