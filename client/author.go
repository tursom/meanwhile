package main

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"os"
	"regexp"
	"strings"
)

const authorUsage = `author preview [文件或 -]
  author apply 版本号 --approval 确认摘要 [文件或 -]（须指定 --save 和 --branch）
  author history [--limit 1到100]`

var requestID = regexp.MustCompile(`^[A-Za-z0-9_.:-]{1,128}$`)

func authorToken(game string) (string, error) {
	for _, key := range []string{"STORY_AUTHOR_TOKEN", "STORY_ADMIN_TOKEN"} {
		if token := os.Getenv(key); token != "" && token != game {
			return token, nil
		}
	}
	if game != "" {
		return "", errors.New("author apply 需要独立的 STORY_AUTHOR_TOKEN 或 STORY_ADMIN_TOKEN")
	}
	return "", nil // Local no-token mode still requires version and approval.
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
	body := map[string]any{}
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
		body["version"], body["approval"], body["request_id"] = args[0], args[2], opt.id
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
	body["draft"] = draft
	return "/author/" + action, body, err
}
