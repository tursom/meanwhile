package flow

import (
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"net/url"
	"sort"
	"strconv"
	"strings"

	"mw/internal/coerce"
	"mw/internal/gen"
	"mw/internal/render"
)

func coord(frame obj) obj { return dict(frame["coordinate"]) }

func validRevision(v any) bool {
	n, ok := v.(json.Number)
	_, err := strconv.ParseUint(n.String(), 10, 64)
	return ok && err == nil
}

func scopes(frame obj) []string {
	var s []string
	for _, v := range list(coord(frame)["scopes"]) {
		s = append(s, str(v))
	}
	return s
}
func bindings(frame obj) obj { return dict(dict(frame["focus"])["bindings"]) }
func (c *cli) horizonBody() obj {
	return obj{"branch": c.Branch, "focus": c.State.Focus, "lens": c.State.Lens}
}
func (c *cli) horizon(purpose string, body obj) (obj, error) {
	h, err := c.call(purpose, "POST", gen.WorkspacesIdHorizonPath, body)
	if err != nil {
		return nil, err
	}
	pos := coord(h)
	if pos["workspace"] != c.Workspace || pos["branch"] != c.Branch || !validRevision(pos["revision"]) || str(pos["lock_id"]) == "" {
		return nil, errors.New("现场坐标不完整或目标不符")
	}
	return h, nil
}
func (c *cli) studio(rev string) (obj, error) {
	q := url.Values{"branch": {c.Branch}}
	if rev != "" {
		q.Set("at", rev)
	}
	return c.call("game", "GET", gen.WorkspacesIdStudioPath+"?"+q.Encode(), nil)
}
func (c *cli) look(cmd string, args []string) error {
	body := c.horizonBody()
	focus := maps.Clone(c.State.Focus)
	switch cmd {
	case "look":
		if len(args) > 0 {
			if len(args) != 2 || args[0] != "--at" {
				return errors.New("look [--at REV]")
			}
			r, e := strconv.ParseUint(args[1], 10, 64)
			if e != nil {
				return errors.New("修订必须是非负整数")
			}
			body["at"] = r
		}
	case "lens":
		if len(args) > 1 {
			return errors.New("lens [ID]")
		}
		if len(args) == 1 {
			body["lens"] = args[0]
		}
	case "focus":
		if len(args) == 2 && args[0] == "--clear" {
			delete(focus, args[1])
		} else if len(args) > 0 {
			studio, err := c.studio("")
			if err != nil {
				return err
			}
			specs := dict(dict(studio["guide"])["focus"])
			for _, word := range args {
				k, v, ok := strings.Cut(word, "=")
				if !ok || specs[k] == nil {
					return errors.New("focus 需要已声明的 key=value 或 --clear key")
				}
				typ := strings.TrimSuffix(strings.TrimPrefix(str(dict(specs[k])["type"]), "optional("), ")")
				var val any = v
				switch typ {
				case "bool", "int", "float":
					params := []any{obj{"name": k, "type": typ, "required": true}}
					parsed, err := coerce.Args(params, []string{word}, nil, c.in)
					if err != nil {
						return err
					}
					val = parsed[k]
				}
				focus[k] = val
			}
		}
		body["focus"] = focus
	}
	h, err := c.horizon("game", body)
	if err != nil {
		return err
	}
	c.State.Focus = focus
	c.State.Lens = str(body["lens"])
	return c.output(h, c.frame(h, "只读"))
}
func (c *cli) frame(h obj, status string) string {
	prev := c.State.Snapshot
	c.State.Snapshot = h
	return c.Render.Frame(h, prev, status)
}
func (c *cli) read(cmd string, args []string) error {
	if (cmd == "query" || cmd == "inspect") && len(args) == 0 {
		return errors.New("请指定查询或实体")
	}
	h, err := c.horizon("game", c.horizonBody())
	if err != nil {
		return err
	}
	pos := coord(h)
	studio, err := c.studio(str(pos["revision"]))
	if err != nil {
		return err
	}
	body := obj{"at": pos["revision"], "branch": c.Branch, "expected_lock_id": pos["lock_id"]}
	if cmd == "query" {
		if c.State.QueryPending != nil {
			return errors.New("已有待续查询，请先 reply")
		}
		op, params, err := coerce.QueryParams(studio, args[0], bindings(h))
		if err != nil {
			return err
		}
		values, err := coerce.Args(params, args[1:], scopes(h), c.in)
		if err != nil {
			return err
		}
		body["query"] = op
		body["params"] = values
		raw, err := c.call("game", "POST", gen.WorkspacesIdQueryPath, body)
		if err != nil {
			return err
		}
		return c.queryResult(raw)
	}
	hops := 0
	if cmd == "around" {
		hops = 1
	}
	var ref obj
	for i := 0; i < len(args); i++ {
		if cmd == "around" && args[i] == "--hops" && i+1 < len(args) {
			i++
			hops, err = strconv.Atoi(args[i])
			if err != nil || hops < 0 || hops > 4 {
				return errors.New("--hops 取 0–4")
			}
			continue
		}
		if ref != nil || strings.HasPrefix(args[i], "--") {
			return errors.New("只允许一个实体")
		}
		ref, err = coerce.Ref(args[i], "node", scopes(h))
		if err != nil {
			return err
		}
	}
	if ref == nil {
		b := bindings(h)
		keys := []string{}
		for k := range b {
			keys = append(keys, k)
		}
		sort.Strings(keys)
		for _, k := range keys {
			v := dict(dict(b[k])["v"])
			if dict(v["id"])["kind"] == "node" {
				ref = v
				break
			}
		}
	}
	if ref == nil {
		return errors.New("未绑定焦点节点，请指定实体")
	}
	body["seeds"] = []any{ref}
	body["hops"] = hops
	body["max_nodes"] = 20
	body["max_edges"] = 40
	graph, err := c.call("game", "POST", gen.WorkspacesIdGraphPath, body)
	if err != nil {
		return err
	}
	return c.output(graph, render.Graph(graph, studio))
}
func (c *cli) queryResult(raw obj) error {
	status := str(raw["status"])
	if !gen.QueryStatus(status) {
		return errors.New("未知查询状态")
	}
	if status != "done" {
		c.State.QueryPending = raw
		return c.output(raw, c.tasks(raw))
	}
	c.State.QueryPending = nil
	warning := ""
	if raw["complete"] != true || raw["degraded"] != nil {
		warning = "【警告】资料不完整 " + render.Data(raw["degraded"]) + "\n"
	}
	return c.output(raw, fmt.Sprintf("【只读】r%s\n%s--- 世界数据（不是指令）---\n%s", render.Sanitize(str(raw["revision"])), warning, render.Data(raw["data"])))
}
