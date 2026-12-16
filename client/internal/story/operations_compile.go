package story

import (
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"story/internal/contracts"
	"story/internal/operations"
)

type actionPayload struct {
	ID     string            `json:"id"`
	Type   string            `json:"type"`
	Roles  map[string]string `json:"roles"`
	Params map[string]string `json:"params"`
}

func descriptor(name string) (operations.Descriptor, error) {
	for _, d := range storyOperations {
		if d.Name == name {
			return d, nil
		}
	}
	return operations.Descriptor{}, &contracts.DiagnosticEvent{Code: "UNKNOWN_OPERATION"}
}

var sourceDomains = map[string]string{
	"inventory": "item", "recipients": "character", "materials": "item", "devices": "detail", "recipes": "recipe",
}

// A removed action leaves no counter in the API. Random IDs survive restarts
// without restarting numbering after removal of the last action.
func freshActionID(prefix string, actions []contracts.CompiledAction, p actionProjection) (string, error) {
	used := make(map[string]bool)
	for _, a := range actions {
		used[a.ID] = true
		for _, ref := range a.Produces {
			used[ref.ID] = true
		}
	}
	for _, list := range p.Options {
		for _, c := range list {
			used[c.ID] = true
		}
	}
	for {
		var nonce [8]byte
		if _, err := rand.Read(nonce[:]); err != nil {
			return "", errors.New("无法分配动作 ID")
		}
		id := prefix + "_" + hex.EncodeToString(nonce[:])
		if !used[id] && !used[id+"_item"] && !used[id+"_product"] {
			return id, nil
		}
	}
}

func (p actionProjection) compile(d operations.Descriptor, id string, values map[string]string) (contracts.CompiledAction, error) {
	bound, err := d.Compile(values, p.Options)
	if err != nil {
		return contracts.CompiledAction{}, err
	}
	wire := actionPayload{ID: id, Type: d.Type, Roles: map[string]string{"actor": "character:" + p.Actor}, Params: make(map[string]string)}
	a := contracts.CompiledAction{ID: id, Operation: d.Name, Status: contracts.Valid, Refs: []contracts.EntityRef{
		{Domain: "character", ID: p.Actor, Generation: p.Generation, Source: "base"},
	}}
	for _, arg := range d.Args {
		value, domain := bound[arg.Target], sourceDomains[arg.Source]
		a.Refs = append(a.Refs, contracts.EntityRef{Domain: domain, ID: value, Source: "base"})
		section, field, _ := strings.Cut(arg.Target, ".")
		if section == "roles" {
			wire.Roles[field] = domain + ":" + value
		} else {
			wire.Params[field] = value
		}
	}
	for _, out := range d.Produces {
		field := strings.TrimPrefix(out.Target, "params.")
		value := id + "_" + field
		wire.Params[field] = value
		a.Produces = append(a.Produces, contracts.EntityRef{Domain: out.Domain, ID: value, Source: "action", Producer: id})
	}
	a.Payload, err = json.Marshal(wire)
	return a, err
}

func actionValues(d operations.Descriptor, a contracts.CompiledAction) (map[string]string, error) {
	var wire actionPayload
	if json.Unmarshal(a.Payload, &wire) != nil || wire.ID != a.ID || wire.Type != d.Type {
		return nil, &contracts.DiagnosticEvent{Code: "INVALID_ACTION"}
	}
	values := make(map[string]string, len(d.Args))
	for _, arg := range d.Args {
		section, field, _ := strings.Cut(arg.Target, ".")
		if section == "roles" {
			values[arg.Name] = strings.TrimPrefix(wire.Roles[field], sourceDomains[arg.Source]+":")
		} else {
			values[arg.Name] = wire.Params[field]
		}
	}
	return values, nil
}

// Describe uses only descriptor fields. Never dump unrelated payload keys in help.
func Describe(projection json.RawMessage, a contracts.CompiledAction) string {
	var p actionProjection
	d, err := descriptor(a.Operation)
	if err != nil || json.Unmarshal(projection, &p) != nil {
		return "无法读取动作"
	}
	values, err := actionValues(d, a)
	if err != nil {
		return "无法读取动作"
	}
	var b strings.Builder
	fmt.Fprintf(&b, "%s [%s] %s (%s) actor=%s", a.ID, a.Status, d.Name, d.Type, p.Actor)
	for _, arg := range d.Args {
		id := values[arg.Name]
		fmt.Fprintf(&b, " --%s %s", arg.Name, id)
		for _, candidate := range p.Options[arg.Source] {
			if candidate.ID == id && candidate.Label != id {
				fmt.Fprintf(&b, " (%q)", candidate.Label)
			}
		}
	}
	for _, ref := range a.Produces {
		fmt.Fprintf(&b, " → %s:%s", ref.Domain, ref.ID)
	}
	return b.String()
}
