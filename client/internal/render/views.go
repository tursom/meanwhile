package render

import (
	"fmt"
	"reflect"
	"strings"
)

func change(compare bool, old, current any) string {
	if compare {
		if old == nil {
			return "[+] "
		}
		if !reflect.DeepEqual(old, current) {
			return "[~] "
		}
	}
	return ""
}

func incomplete(view object) bool {
	return view["complete"] == false || view["degraded"] != nil
}

func warning(view object) string {
	reason := "complete=false"
	if view["degraded"] != nil {
		reason = Data(view["degraded"])
	}
	return "【警告】资料不完整（" + reason + "），切勿据此断定全局无影响。"
}

func writeViews(b *strings.Builder, frame, previous object) {
	old := make(map[string]object)
	for _, v := range list(previous["views"]) {
		if view := obj(v); view["empty"] != true {
			old[text(view["op"])] = view
		}
	}
	for _, v := range list(frame["views"]) {
		view := obj(v)
		if view["empty"] == true && !incomplete(view) {
			continue // Horizon already applied hide_empty.
		}
		op := text(view["op"])
		prior := old[op]
		delete(old, op)
		fmt.Fprintf(b, "[%s]", Sanitize(first(view, "label", "alias", "op")))
		if s := text(view["summary"]); s != "" {
			b.WriteString(" " + Sanitize(s))
		}
		b.WriteByte('\n')
		if incomplete(view) {
			b.WriteString("  " + warning(view) + "\n")
		}
		if view["empty"] != true {
			compare := previous != nil && !incomplete(view) && !incomplete(prior)
			writeRows(b, view, prior, compare)
		}
	}
	// A missing projection may have been locked or redacted. Do not replay it.
	if len(old) > 0 {
		fmt.Fprintf(b, "  [-] %d 个视图不再显示\n", len(old))
	}
}

func rows(v any) []any {
	if m := obj(v); tag(m) == "list" {
		return list(m["v"])
	}
	if a, ok := v.([]any); ok {
		return a
	}
	if v == nil {
		return nil
	}
	return []any{v}
}

func record(v any) object {
	m := obj(v)
	switch tag(m) {
	case "map":
		return obj(m["v"])
	case "":
		return m
	default:
		return nil
	}
}

func writeRows(b *strings.Builder, view, prior object, compare bool) {
	current, old := rows(view["data"]), rows(prior["data"])
	fields := obj(view["fields"])
	if len(current) == 1 && len(record(current[0])) != 0 && len(old) <= 1 {
		var prev object
		if len(old) == 1 {
			prev = record(old[0])
		}
		writeKV(b, record(current[0]), prev, fields, compare)
		return
	}
	if len(current) == 0 {
		b.WriteString("  []\n")
	}
	columns := tableColumns(current)
	if len(columns) != 0 {
		labels := make([]string, len(columns))
		for i, k := range columns {
			labels[i] = fieldName(fields, k)
		}
		b.WriteString("  " + strings.Join(labels, " | ") + "\n")
	}
	// Projected rows have no mandatory primary key. Match by id if present,
	// otherwise compare positions rather than guessing an entity from text.
	byID := make(map[string][]any)
	for i, row := range old {
		key := rowKey(row, i)
		byID[key] = append(byID[key], row)
	}
	removed := len(old)
	for i, v := range current {
		key := rowKey(v, i)
		var prev any
		if matches := byID[key]; len(matches) > 0 {
			prev, byID[key] = matches[0], matches[1:]
			removed--
		}
		row := record(v)
		if row != nil && record(prev) != nil {
			prev, v = record(prev), row
		}
		mark := change(compare, prev, v)
		if row == nil {
			fmt.Fprintf(b, "  %s%s\n", mark, Data(v))
			continue
		}
		if len(columns) == 0 {
			fmt.Fprintf(b, "  %s%s\n", mark, dataMap(row, fields))
			continue
		}
		cells := make([]string, len(columns))
		for j, k := range columns {
			cells[j] = Data(row[k])
		}
		fmt.Fprintf(b, "  %s%s\n", mark, strings.Join(cells, " | "))
	}
	if compare && removed > 0 {
		fmt.Fprintf(b, "  [-] %d 行不再显示\n", removed)
	}
}

func writeKV(b *strings.Builder, row, prev, fields object, compare bool) {
	for _, k := range keys(row) {
		mark := change(compare, prev[k], row[k])
		value := Data(row[k])
		if mark == "[~] " {
			value = Data(prev[k]) + " -> " + value
		}
		fmt.Fprintf(b, "  %s%s: %s\n", mark, fieldName(fields, k), value)
	}
	if compare {
		for _, k := range keys(prev) {
			if _, ok := row[k]; !ok {
				fmt.Fprintf(b, "  [-] %s\n", fieldName(fields, k))
			}
		}
	}
}

func rowKey(v any, i int) string {
	if id := record(v)["id"]; id != nil {
		return "id:" + jsonKey(id)
	}
	return fmt.Sprint(i)
}

// Only rectangular records can form a compact table without inventing cells.
func tableColumns(rows []any) []string {
	var columns []string
	for i, v := range rows {
		ks := keys(record(v))
		if i != 0 && !reflect.DeepEqual(ks, columns) {
			return nil
		}
		columns = ks
	}
	return columns
}
