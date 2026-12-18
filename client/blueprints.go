package main

import (
	"cmp"
	"encoding/json"
	"errors"
	"flag"
	"io"
	"net/url"
	"strconv"
	"strings"
)

// Read commands accept either flags or a JSON object. Only forward the query
// fields of this operation, never arbitrary JSON (in particular credentials).
func (opt options) blueprintQuery(cmd string, args []string, in io.Reader) (url.Values, error) {
	q := url.Values{}
	invalid := errors.New("蓝图查询参数无效，请核对 branch、at 或分页参数")
	add := func(name, value string) error {
		if q.Has(name) || strings.TrimSpace(value) == "" {
			return invalid
		}
		switch {
		case name == "branch", name == "cursor" && cmd == "blueprint-history":
			if name == "branch" && (!validName(value) || opt.branch != "" && value != opt.branch) {
				return invalid
			}
		case name == "at" && (cmd == "studio" || cmd == "blueprints"),
			name == "limit" && cmd == "blueprint-history":
			n, err := strconv.ParseUint(value, 10, 64)
			if err != nil || name == "limit" && (n == 0 || n > 100) {
				return invalid
			}
		default:
			return invalid
		}
		q.Set(name, value)
		return nil
	}
	if len(args) == 1 && !strings.HasPrefix(args[0], "--") {
		data, err := readObject(args[0], in)
		if err != nil {
			return nil, err
		}
		var params object
		if json.Unmarshal(data, &params) != nil {
			return nil, invalid
		}
		for name, raw := range params {
			value := string(raw)
			if name == "branch" || name == "cursor" {
				value = blueprintString(raw)
			}
			if err := add(name, value); err != nil {
				return nil, err
			}
		}
	} else {
		fs := flag.NewFlagSet(cmd, flag.ContinueOnError)
		fs.SetOutput(io.Discard)
		for _, key := range []string{"at", "cursor", "limit"} {
			fs.Func(key, "", func(value string) error { return add(key, value) })
		}
		if fs.Parse(args) != nil || fs.NArg() != 0 {
			return nil, invalid
		}
	}
	if !q.Has("branch") {
		q.Set("branch", cmp.Or(opt.branch, "main"))
	}
	return q, nil
}

func blueprintString(raw json.RawMessage) string {
	var s string
	if json.Unmarshal(raw, &s) != nil || strings.TrimSpace(s) == "" {
		return ""
	}
	return s
}

// The signed draft is immutable. CLI options are assertions, never defaults
// to inject into a previously reviewed request.
func (opt options) checkBlueprintBody(cmd string, body object) error {
	var draft object
	var rev *uint64
	var changes []object
	if json.Unmarshal(body["draft"], &draft) != nil || draft["token"] != nil ||
		json.Unmarshal(draft["expected_rev"], &rev) != nil || rev == nil ||
		json.Unmarshal(draft["changes"], &changes) != nil || len(changes) == 0 ||
		blueprintString(draft["source_lock_id"]) == "" {
		return errors.New("需要完整蓝图 draft，含 expected_rev、source_lock_id 和 changes")
	}
	branch, id := blueprintString(draft["branch"]), blueprintString(draft["request_id"])
	if !validName(branch) || id == "" || opt.branch != "" && branch != opt.branch || opt.id != "" && id != opt.id {
		return errors.New("请核对 draft.branch 和 draft.request_id，须与命令行一致")
	}
	fields := 1
	if cmd != "blueprint-resolve" {
		if blueprintString(body["selection"]) == "" {
			return errors.New("蓝图预演和应用需要原稿与 selection")
		}
		fields++
	}
	if cmd == "blueprint-apply" {
		if blueprintString(body["approval"]) == "" || string(body["confirm"]) != "true" {
			return errors.New("蓝图应用需要获批原稿、selection、approval 与 confirm=true")
		}
		fields += 2
	}
	if len(body) != fields {
		return errors.New("蓝图请求包含多余字段")
	}
	return nil
}

func validBlueprintResult(cmd, status string, request object, data []byte) bool {
	var reply, draft object
	if json.Unmarshal(data, &reply) != nil || json.Unmarshal(request["draft"], &draft) != nil {
		return false
	}
	selection := blueprintString(reply["selection"])
	approval := blueprintString(reply["approval"])
	if (status == "blocked" && cmd != "blueprint-apply") || (status == "no_change" && cmd == "blueprint-resolve") {
		return selection == "" && approval == ""
	}
	if cmd != "blueprint-apply" {
		var blockers []string
		if json.Unmarshal(reply["blockers"], &blockers) != nil || blockers == nil || len(blockers) != 0 {
			return false
		}
	}
	if blueprintString(reply["target_lock_id"]) == "" {
		return false
	}
	if cmd == "blueprint-resolve" {
		return status == "resolved" && selection != "" && approval == ""
	}
	var rev *uint64
	if json.Unmarshal(reply["revision"], &rev) != nil || rev == nil || selection != "" || blueprintString(reply["report_digest"]) == "" ||
		blueprintString(reply["source_lock_id"]) != blueprintString(draft["source_lock_id"]) {
		return false
	}
	if cmd == "blueprint-preview" {
		return status == "ready" && approval != "" && string(reply["revision"]) == string(draft["expected_rev"]) &&
			blueprintString(reply["plan_digest"]) != "" && blueprintString(reply["result_digest"]) != ""
	}
	return status == "committed" && approval == "" &&
		blueprintString(reply["branch"]) == blueprintString(draft["branch"]) &&
		blueprintString(reply["request_id"]) == blueprintString(draft["request_id"])
}
