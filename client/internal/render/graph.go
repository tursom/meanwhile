package render

import (
	"encoding/json"
	"fmt"
	"strings"
)

// Graph uses only the labels of components actually present in the projection.
func Graph(graph, studio map[string]any) string {
	labels := obj(obj(obj(studio["guide"])["labels"])["components"])
	var b strings.Builder
	writeGraph(&b, graph, labels, nil)
	return strings.TrimSuffix(b.String(), "\n")
}

func writeGraph(b *strings.Builder, graph, labels, previous object) {
	b.WriteString("[局部图]")
	if graph["revision"] != nil {
		fmt.Fprintf(b, " %s r%s", Sanitize(text(graph["branch"])), Data(graph["revision"]))
	}
	fmt.Fprintf(b, " 节点=%d 边=%d\n", len(list(graph["nodes"])), len(list(graph["edges"])))
	if graph["truncated"] == true {
		fmt.Fprintf(b, "  【警告】资料不完整：图已截断（省略节点=%s 边=%s）\n", Data(graph["omitted_nodes"]), Data(graph["omitted_edges"]))
	}
	for _, kind := range []string{"nodes", "edges"} {
		old := make(map[string]any)
		for _, v := range list(previous[kind]) {
			old[jsonKey(obj(v)["id"])] = v
		}
		for _, v := range list(graph[kind]) {
			e := obj(v)
			id := jsonKey(e["id"])
			mark := change(previous != nil, old[id], v)
			delete(old, id)
			if kind == "nodes" {
				fmt.Fprintf(b, "  %s节点 %s (度=%s)\n", mark, Data(e["id"]), Data(e["degree"]))
			} else {
				fmt.Fprintf(b, "  %s边 %s: %s -> %s\n", mark, Data(e["id"]), Data(e["src"]), Data(e["dst"]))
			}
			components(b, e, labels)
		}
		if len(old) > 0 {
			fmt.Fprintf(b, "  [-] %s: %d 项不再显示\n", kind, len(old))
		}
	}
}

// Match by the complete wire identity, not the potentially ambiguous display ID.
func jsonKey(v any) string {
	encoded, _ := json.Marshal(v)
	return string(encoded)
}

func components(b *strings.Builder, e, labels object) {
	props := obj(e["props"])
	names := make(object)
	for _, c := range list(e["comps"]) {
		names[text(c)] = true
	}
	for name := range props {
		names[name] = true
	}
	for _, name := range keys(names) {
		b.WriteString("    ")
		if label := text(labels[name]); label != "" {
			fmt.Fprintf(b, "%s（%s）", Sanitize(label), Sanitize(name))
		} else {
			b.WriteString(Sanitize(name))
		}
		if fields := obj(props[name]); len(fields) != 0 {
			b.WriteString(" " + dataMap(fields, nil))
		}
		b.WriteByte('\n')
	}
}
