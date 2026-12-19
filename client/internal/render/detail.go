package render

import (
	"fmt"
	"strings"
)

func actionInfo(a object) string {
	var b strings.Builder
	name := first(a, "alias", "op")
	if label := text(a["label"]); label != "" {
		fmt.Fprintf(&b, "%s（%s）", Sanitize(label), Sanitize(name))
	} else {
		b.WriteString(Sanitize(name))
	}
	if summary := text(a["summary"]); summary != "" {
		b.WriteString("：" + Sanitize(summary))
	}
	perm := text(a["required_perm"])
	if perm != "" {
		b.WriteString(" [" + Sanitize(perm))
		switch perm {
		case "author":
			b.WriteString(" · 需 MW_AUTHOR_TOKEN")
		case "approve":
			b.WriteString(" · 需 MW_COLLAB_TOKEN")
		}
		if a["perm_ready"] == false {
			b.WriteString(" · 当前权限不足")
		}
		b.WriteByte(']')
	}
	if perm == "author" || a["confirm_required"] == true {
		b.WriteString(" [需人工确认]")
	}
	return b.String()
}

// Detail describes one operation. The caller supplies any invocation example
// using its own Renderer.Cmd and the selected target's global arguments.
func Detail(detail map[string]any) string {
	if detail["available"] == false {
		return "【当前不可用】" + Sanitize(text(detail["blocked_reason"]))
	}
	var b strings.Builder
	b.WriteString(actionInfo(detail))
	if text(detail["alias"]) != "" && text(detail["op"]) != "" {
		b.WriteString(" op=" + Data(detail["op"]))
	}
	if scope := text(detail["scope"]); scope != "" {
		b.WriteString(" 作用域=" + Sanitize(scope))
	}
	if len(list(detail["params"])) == 0 {
		b.WriteString("\n  无参数")
	}
	for _, v := range list(detail["params"]) {
		p := obj(v)
		required := "可选"
		if p["required"] == true {
			required = "必填"
		}
		fmt.Fprintf(&b, "\n  %s: %s (%s)", Data(p["name"]), Data(p["type"]), required)
		if values := list(p["enum_values"]); len(values) != 0 {
			b.WriteString(" 枚举=" + joined(values, " | "))
		}
		for _, k := range []string{"min", "max"} {
			if p[k] != nil {
				b.WriteString(" " + k + "=" + Data(p[k]))
			}
		}
		if p["bound_value"] != nil {
			b.WriteString(" 已绑定=" + Data(p["bound_value"]))
		}
		if desc := text(p["description"]); desc != "" {
			b.WriteString(" — " + Sanitize(desc))
		}
	}
	return b.String()
}
