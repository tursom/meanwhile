package story

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"maps"
	"slices"
	"strings"

	"story/internal/contracts"
	"story/internal/operations"
)

func operationHelp(p actionProjection) string {
	var b strings.Builder
	fmt.Fprintf(&b, "受控者 %s · 现场候选（以预演为准）\n", p.Actor)
	available := false
	for _, d := range storyOperations {
		if d.Available(p.Options) {
			available = true
			fmt.Fprintf(&b, "draft action %s --help：%s\n", d.Name, d.Summary)
		}
	}
	if !available {
		b.WriteString("当前没有候选齐全的动作。\n")
	}
	b.WriteString("draft action 后接：动作名及参数，或 show / update ID --参数 值 / patch ID --stdin / remove ID。")
	return b.String()
}

func actionHelp(p actionProjection, d operations.Descriptor) string {
	help := d.Help(p.Options)
	command := []string{"draft", "action", d.Name}
	for _, arg := range d.Args {
		choices := p.Options[arg.Source]
		if len(choices) != 1 || !projectionID.MatchString(choices[0].ID) {
			return help
		}
		command = append(command, "--"+arg.Name, choices[0].ID)
	}
	return help + "\n现场示例：" + strings.Join(command, " ")
}

// A patch may use named arguments or their structured payload paths. Reject
// duplicate JSON keys and attempts to edit anything outside the descriptor.
func operationPatch(d operations.Descriptor, raw json.RawMessage) (map[string]string, error) {
	invalid := &contracts.DiagnosticEvent{Code: "INVALID_PATCH"}
	if !json.Valid(raw) {
		return nil, invalid
	}
	dec := json.NewDecoder(bytes.NewReader(raw))
	values := map[string]string{}
	var object func(string) error
	object = func(section string) error {
		if tok, _ := dec.Token(); tok != json.Delim('{') || !dec.More() {
			return invalid
		}
		seen := make(map[string]bool)
		for dec.More() {
			key, _ := dec.Token()
			name, ok := key.(string)
			if !ok || seen[name] {
				return invalid
			}
			seen[name] = true
			if section == "" && (name == "roles" || name == "params") {
				if err := object(name); err != nil {
					return err
				}
				continue
			}
			var value string
			if dec.Decode(&value) != nil || value == "" {
				return invalid
			}
			if section != "" {
				target := section + "." + name
				name = ""
				for _, arg := range d.Args {
					if arg.Target == target {
						name = arg.Name
						if section == "roles" {
							value = strings.TrimPrefix(value, sourceDomains[arg.Source]+":")
						}
					}
				}
			}
			if _, ok := d.Argument(name); !ok || values[name] != "" || value == "" {
				return invalid
			}
			values[name] = value
		}
		if tok, _ := dec.Token(); tok != json.Delim('}') {
			return invalid
		}
		return nil
	}
	if err := object(""); err != nil {
		return nil, err
	}
	return values, nil
}

// Action edits one operation atomically. A nil list denotes a pure query;
// removing the final action deliberately returns a non-nil empty slice.
func Action(projection json.RawMessage, actions []contracts.CompiledAction, args []string, patch json.RawMessage) ([]contracts.CompiledAction, string, error) {
	var p actionProjection
	if json.Unmarshal(projection, &p) != nil || !projectionID.MatchString(p.Actor) || p.Options == nil {
		return nil, "", invalidProjection()
	}
	usage := errors.New("请用 draft action --help 查看命令和参数")
	if len(patch) > 0 && (len(args) != 2 || args[0] != "patch") {
		return nil, "", usage
	}
	if len(args) == 0 || (len(args) == 1 && (args[0] == "--help" || args[0] == "help" || args[0] == "add")) {
		return nil, operationHelp(p), nil
	}
	if args[0] == "add" {
		args = args[1:]
		if len(args) == 1 && args[0] == "--help" {
			return nil, operationHelp(p), nil
		}
		if _, err := descriptor(args[0]); err != nil {
			return nil, "", err
		}
	}
	if args[0] == "show" && len(args) == 1 {
		if len(actions) == 0 {
			return nil, "暂无动作。", nil
		}
		var lines []string
		for _, a := range actions {
			lines = append(lines, Describe(projection, a))
		}
		return nil, strings.Join(lines, "\n"), nil
	}
	if len(args) == 2 && args[1] == "--help" && slices.Contains([]string{"show", "update", "remove", "patch"}, args[0]) {
		return nil, operationHelp(p), nil
	}
	idx := -1
	name, flags := args[0], args[1:]
	switch name {
	case "show", "remove", "update", "patch":
		if len(flags) == 0 || (name != "update" && len(flags) != 1) {
			return nil, "", usage
		}
		idx = slices.IndexFunc(actions, func(a contracts.CompiledAction) bool { return a.ID == flags[0] })
		if idx < 0 {
			return nil, "", &contracts.DiagnosticEvent{Code: "UNKNOWN_ACTION"}
		}
		switch name {
		case "show":
			return nil, Describe(projection, actions[idx]), nil
		case "remove":
			next := make([]contracts.CompiledAction, 0, len(actions)-1)
			next = append(next, actions[:idx]...)
			next = append(next, actions[idx+1:]...)
			invalidateConsumers(next, actions[idx].ID)
			return next, "已移除动作 " + actions[idx].ID, nil
		}
		name, flags = actions[idx].Operation, flags[1:]
	case "help":
		if len(flags) != 1 {
			return nil, "", usage
		}
		name, flags = flags[0], []string{"--help"}
	}
	d, err := descriptor(name)
	if err != nil {
		return nil, "", err
	}
	if len(flags) == 1 && flags[0] == "--help" {
		return nil, actionHelp(p, d), nil
	}
	var changes map[string]string
	if args[0] == "patch" {
		changes, err = operationPatch(d, patch)
	} else {
		changes, err = d.Parse(flags)
	}
	if err != nil {
		return nil, "", err
	}
	var id string
	if idx >= 0 {
		if len(changes) == 0 {
			return nil, "", usage
		}
		prior, e := actionValues(d, actions[idx])
		if e != nil {
			return nil, "", e
		}
		maps.Copy(prior, changes)
		changes, id = prior, actions[idx].ID
	} else {
		id, err = freshActionID(d.IDPrefix, actions, p)
		if err != nil {
			return nil, "", err
		}
	}
	compiled, err := p.compile(d, id, changes)
	if err != nil {
		return nil, "", err
	}
	next := slices.Clone(actions)
	if idx < 0 {
		next = append(next, compiled)
	} else {
		next[idx] = compiled
		invalidateConsumers(next, id)
	}
	return next, Describe(projection, compiled), nil
}

// References to draft outputs may only point at earlier producers.
func invalidateConsumers(actions []contracts.CompiledAction, producer string) {
	changed := map[string]bool{producer: true}
	for i, a := range actions {
		for _, ref := range a.Refs {
			if changed[ref.Producer] {
				actions[i].Status = contracts.Invalidated
				changed[a.ID] = true
				break
			}
		}
	}
}
