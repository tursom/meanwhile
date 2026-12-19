// Package coerce converts CLI arguments and Horizon bindings into v2 wire values.
package coerce

import (
	"fmt"
	"io"
	"slices"
	"sort"
	"strings"
)

func object(x any) map[string]any {
	m, _ := x.(map[string]any)
	return m
}

func text(x any) string {
	s, _ := x.(string)
	return s
}

func inner(typ, wrapper string) (string, bool) {
	if s, ok := strings.CutPrefix(typ, wrapper+"("); ok && strings.HasSuffix(s, ")") {
		return strings.TrimSuffix(s, ")"), true
	}
	return typ, false
}

func leaf(typ string) string {
	for {
		typ, _ = inner(typ, "optional")
		item, list := inner(typ, "list")
		if !list {
			return typ
		}
		typ = item
	}
}

type rule struct {
	typ      string
	enum     []string
	min, max any
	scopes   []string
}

func parameter(p map[string]any, scopes []string) (rule, error) {
	r := rule{typ: text(p["type"]), min: p["min"], max: p["max"], scopes: scopes}
	switch values := p["enum_values"].(type) {
	case nil:
	case []string:
		r.enum = values
	case []any:
		for _, v := range values {
			s, ok := v.(string)
			if !ok {
				return r, fmt.Errorf("枚举选项必须是字符串")
			}
			r.enum = append(r.enum, s)
		}
	default:
		return r, fmt.Errorf("enum_values 必须是数组")
	}
	switch leaf(r.typ) {
	case "int", "float", "str", "bool", "decimal", "rational", "ref", "ref(any)", "ref(node)", "ref(edge)":
	default:
		if len(r.enum) == 0 || r.typ == "" {
			return r, fmt.Errorf("未知参数类型 %q，请刷新操作说明", r.typ)
		}
	}
	return r, nil
}

// Args boxes explicit assignments in preference to bound_value. The native
// runtime checks the entire key set, including unbound optional parameters.
func Args(params []any, words []string, scopes []string, stdin io.Reader) (map[string]any, error) {
	declared := make(map[string]bool, len(params))
	for _, item := range params {
		name := text(object(item)["name"])
		if name == "" || declared[name] || strings.EqualFold(name, "token") {
			return nil, fmt.Errorf("参数名为空、重复或保留: %q", name)
		}
		declared[name] = true
	}
	assignments := make(map[string]string, len(words))
	usedStdin := false
	for _, word := range words {
		name, raw, ok := strings.Cut(word, "=")
		if !ok || name == "" {
			return nil, fmt.Errorf("请按 参数名=值 传参")
		}
		if !declared[name] {
			return nil, fmt.Errorf("未知参数 %q，请核对参数名", name)
		}
		if _, exists := assignments[name]; exists {
			return nil, fmt.Errorf("参数 %q 重复，请只指定一次", name)
		}
		if raw == "@-" {
			if usedStdin {
				return nil, fmt.Errorf("@- 只能使用一次，其余参数请用 @file")
			}
			usedStdin = true
		}
		assignments[name] = raw
	}
	args := make(map[string]any, len(params))
	for _, item := range params {
		p := object(item)
		name := text(p["name"])
		r, err := parameter(p, scopes)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", name, err)
		}
		value := p["bound_value"]
		if raw, given := assignments[name]; given {
			value, err = r.parse(raw, stdin)
		} else if value == nil {
			_, optional := inner(r.typ, "optional")
			if !optional || p["required"] == true {
				return nil, fmt.Errorf("缺少必填参数，请传 %s=<%s>", name, r.typ)
			}
			value = box("null", nil)
		}
		if err == nil {
			err = r.check(value)
		}
		if err != nil {
			return nil, fmt.Errorf("%s: %w", name, err)
		}
		args[name] = value
	}
	return args, nil
}

// QueryParams resolves both queries and views from the locked Studio summary.
// Direct queries do not have access to the server's guide.bind mappings.
func QueryParams(studio map[string]any, op string, bindings map[string]any) (string, []any, error) {
	guide := object(studio["guide"])
	if full := text(object(guide["query_aliases"])[op]); full != "" {
		op = full
	}
	queries := object(object(studio["ops"])["queries"])
	schema := object(queries[op])
	if schema == nil {
		schema = object(object(studio["views"])[op])
	}
	if schema == nil {
		return "", nil, fmt.Errorf("未知查询或视图 %q，请核对别名或全名", op)
	}
	names := make([]string, 0, len(schema))
	for name := range schema {
		names = append(names, name)
	}
	sort.Strings(names)
	params := make([]any, 0, len(names))
	focus := object(guide["focus"])
	for _, name := range names {
		typ := text(schema[name])
		base, optional := inner(typ, "optional")
		enum := object(object(studio["enums"])[leaf(typ)])["values"]
		if enum == nil {
			enum = []any{}
		}
		p := map[string]any{"name": name, "type": typ, "required": !optional,
			"enum_values": enum, "description": nil, "min": nil, "max": nil}
		r, err := parameter(p, nil)
		if err != nil {
			return "", nil, fmt.Errorf("%s: %w", name, err)
		}
		// In particular, distinct nominal enums can share the same wire string.
		focusType := text(object(focus[name])["type"])
		source, _ := inner(focusType, "optional")
		compatible := source == base || ((base == "ref" || base == "ref(any)") && refType(source))
		focusRule := rule{typ: focusType, enum: r.enum}
		if v := bindings[name]; v != nil && compatible && focusRule.check(v) == nil && r.check(v) == nil {
			p["bound_value"] = v
		}
		params = append(params, p)
	}
	return op, params, nil
}

func refType(typ string) bool {
	return typ == "ref" || typ == "ref(any)" || typ == "ref(node)" || typ == "ref(edge)"
}

// Ref parses [scope:]id and returns a persistent EntityRef, not a tagged Value.
func Ref(raw string, kind string, scopes []string) (map[string]any, error) {
	if err := inline(raw); err != nil {
		return nil, err
	}
	scope, id, explicit := strings.Cut(raw, ":")
	if !explicit {
		if len(scopes) != 1 {
			return nil, fmt.Errorf("无法确定唯一作用域，请使用 scope:id")
		}
		scope, id = scopes[0], raw
	}
	ref := map[string]any{"origin": "persistent", "scope": scope,
		"id": map[string]any{"kind": kind, "id": id}}
	if err := checkRef(ref, "ref", scopes); err != nil {
		return nil, err
	}
	return ref, nil
}

func checkRef(ref map[string]any, typ string, scopes []string) error {
	id := object(ref["id"])
	kind := text(id["kind"])
	if len(ref) != 3 || len(id) != 2 || (kind != "node" && kind != "edge") || strings.TrimSpace(text(id["id"])) == "" {
		return fmt.Errorf("需要 node 或 edge 引用，格式为 scope:id，id 不能为空")
	}
	if (typ == "ref(node)" && kind != "node") || (typ == "ref(edge)" && kind != "edge") {
		return fmt.Errorf("需要 %s 引用", typ)
	}
	switch ref["origin"] {
	case "persistent":
		scope := text(ref["scope"])
		if strings.TrimSpace(scope) == "" || (len(scopes) > 0 && !slices.Contains(scopes, scope)) {
			return fmt.Errorf("请使用有效作用域，格式为 scope:id")
		}
	case "ephemeral":
		if !uint32Value(ref["overlay"]) {
			return fmt.Errorf("临时引用需要 uint32 overlay")
		}
	default:
		return fmt.Errorf("引用缺少有效 origin")
	}
	return nil
}
