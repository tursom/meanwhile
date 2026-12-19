package coerce

import (
	"encoding/json"
	"fmt"
	"io"
	"math"
	"os"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf8"
)

func box(tag string, v any) map[string]any {
	x := map[string]any{"t": tag}
	if tag != "null" {
		x["v"] = v
	}
	return x
}

func inline(raw string) error {
	if !utf8.ValidString(raw) {
		return fmt.Errorf("请使用 UTF-8 文本")
	}
	s := strings.TrimSpace(raw)
	if strings.HasPrefix(s, "{") || (strings.HasPrefix(s, "[") && strings.Contains(s, "{")) {
		return fmt.Errorf("命令行不能内嵌 JSON 对象，请改用 @file 或 @-")
	}
	return nil
}

func readSource(raw string, stdin io.Reader) (string, error) {
	if raw != "@-" {
		f, err := os.Open(raw[1:])
		if err != nil {
			return "", fmt.Errorf("无法打开 @file: %w", err)
		}
		defer f.Close()
		stdin = f
	}
	if stdin == nil {
		return "", fmt.Errorf("@- 需要标准输入")
	}
	const limit = 64 << 20
	b, err := io.ReadAll(io.LimitReader(stdin, limit+1))
	if err != nil {
		return "", fmt.Errorf("读取输入失败: %w", err)
	}
	if len(b) > limit || !utf8.Valid(b) {
		return "", fmt.Errorf("输入必须是不超过 64 MiB 的 UTF-8 文本")
	}
	return string(b), nil
}

func decode(s string) (any, error) {
	d := json.NewDecoder(strings.NewReader(s))
	d.UseNumber()
	var v any
	if d.Decode(&v) != nil || d.Decode(new(any)) != io.EOF {
		return nil, fmt.Errorf("请输入单个合法 JSON 值")
	}
	return v, nil
}

var numeric = regexp.MustCompile(`^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?$`)

// Reply infers scalars only. Structured replies must be a single tagged Value
// read from a file or stdin, not an object embedded in the command line.
func Reply(raw string, stdin io.Reader) (map[string]any, error) {
	if strings.HasPrefix(raw, "@") {
		s, err := readSource(raw, stdin)
		if err != nil {
			return nil, err
		}
		v, err := decode(s)
		if err != nil {
			return nil, err
		}
		if err := (rule{}).check(v); err != nil {
			return nil, fmt.Errorf("回复需要带 t 标签的 Value: %w", err)
		}
		return object(v), nil
	}
	if err := inline(raw); err != nil {
		return nil, err
	}
	switch raw {
	case "null":
		return box("null", nil), nil
	case "true", "false":
		return box("bool", raw == "true"), nil
	}
	if numeric.MatchString(raw) {
		typ := "int"
		if strings.ContainsAny(raw, ".eE") {
			typ = "float"
		}
		return rule{typ: typ}.literal(raw)
	}
	if n, err := strconv.ParseFloat(raw, 64); err == nil && (math.IsNaN(n) || math.IsInf(n, 0)) {
		return nil, fmt.Errorf("float 必须是有限数")
	}
	return box("str", raw), nil
}

func (r rule) parse(raw string, stdin io.Reader) (any, error) {
	base, optional := inner(r.typ, "optional")
	if strings.HasPrefix(raw, "@") {
		s, err := readSource(raw, stdin)
		if err != nil {
			return nil, err
		}
		trimmed := strings.TrimSpace(s)
		if strings.HasPrefix(trimmed, "{") {
			return decode(trimmed)
		}
		// Text arguments retain whitespace and line endings. Do not expand
		// another @path found inside the file.
		raw = trimmed
		if base == "str" {
			raw = s
		}
	} else if err := inline(raw); err != nil {
		return nil, err
	}
	if optional && raw == "null" {
		return box("null", nil), nil
	}
	if _, list := inner(base, "list"); list {
		v, err := decode(raw)
		if err != nil {
			return nil, fmt.Errorf("列表需要 JSON 数组或 @file: %w", err)
		}
		return r.literal(v)
	}
	return r.literal(raw)
}

// literal boxes untagged input. Tagged objects take the same validation path
// as focus bindings, without coercing their payloads to a different type.
func (r rule) literal(v any) (map[string]any, error) {
	if m := object(v); m != nil {
		return m, nil
	}
	base, optional := inner(r.typ, "optional")
	if optional && v == nil {
		return box("null", nil), nil
	}
	if item, list := inner(base, "list"); list {
		values, ok := v.([]any)
		if !ok {
			return nil, fmt.Errorf("%s 需要 JSON 数组", base)
		}
		r.typ = item
		for i, v := range values {
			x, err := r.literal(v)
			if err != nil {
				return nil, fmt.Errorf("[%d]: %w", i, err)
			}
			values[i] = x
		}
		return box("list", values), nil
	}
	s, ok := v.(string)
	if !ok {
		// JSON list elements retain their native type, including json.Number.
		// rule.check rejects e.g. fractional numbers in a list(int).
		switch base {
		case "int", "float", "bool":
			return box(base, v), nil
		default:
			return nil, fmt.Errorf("需要 %s", base)
		}
	}
	switch base {
	case "int":
		n, err := strconv.ParseInt(s, 10, 64)
		if err != nil {
			return nil, fmt.Errorf("int 需要有符号 64 位十进制整数")
		}
		return box(base, n), nil
	case "float":
		n, err := strconv.ParseFloat(s, 64)
		if err != nil || !numeric.MatchString(s) || math.IsInf(n, 0) || math.IsNaN(n) {
			return nil, fmt.Errorf("float 需要有限十进制数")
		}
		if n == 0 {
			n = 0 // canonical positive zero
		}
		return box(base, n), nil
	case "bool":
		if s != "true" && s != "false" {
			return nil, fmt.Errorf("bool 只能是 true 或 false")
		}
		return box(base, s == "true"), nil
	case "ref", "ref(any)", "ref(node)", "ref(edge)":
		kind := "node"
		if base == "ref(edge)" {
			kind = "edge"
		}
		ref, err := Ref(s, kind, r.scopes)
		if err != nil {
			return nil, err
		}
		return box("ref", ref), nil
	case "decimal", "rational":
		return exactLiteral(base, s)
	default:
		return box("str", s), nil // str and nominal enums
	}
}
