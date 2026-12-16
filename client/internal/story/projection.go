package story

import (
	"encoding/json"
	"regexp"
	"slices"
	"strings"

	"story/internal/contracts"
	"story/internal/operations"
)

type actionProjection struct {
	Actor      string             `json:"actor"`
	Generation *uint64            `json:"generation,omitempty"`
	Options    operations.Options `json:"options"`
}

type actionView struct {
	Observers     []string
	Scene         string
	People, Items map[string]json.RawMessage
	Details       map[string]string
}

type actionProfile struct {
	ID       string `json:"instance_id"`
	Identity struct {
		Name    string
		Aliases []string
	}
}

type actionState struct {
	Controlled string `json:"controlled_id"`
	Characters map[string]struct {
		Inventory []string
		Spatial   struct{ Scene string }
	}
	Items      map[string]struct{ Name string }
	Components map[string]map[string]json.RawMessage
}

type actionBuilding struct {
	Actions          map[string]json.RawMessage
	Sources, Recipes []string
}

var projectionID = regexp.MustCompile(`^[A-Za-z0-9_-]{1,128}$`)

// DisplayName uses the same authorized candidates as action help.
func DisplayName(projection json.RawMessage, source, id string) string {
	var p actionProjection
	if json.Unmarshal(projection, &p) == nil {
		for _, c := range p.Options[source] {
			if c.ID == id && c.Label != "" {
				id = c.Label
				break
			}
		}
	}
	label, _ := json.Marshal(id)
	return string(label)
}

func invalidProjection() error { return &contracts.DiagnosticEvent{Code: "INVALID_PROJECTION"} }

// Project consumes negotiated full material. Never persist profiles, prose, private
// state or another observer's view as a fallback for a missing candidate.
func Project(material json.RawMessage) (json.RawMessage, error) {
	var blocks []struct {
		Kind  string
		Value json.RawMessage
	}
	if json.Unmarshal(material, &blocks) != nil || blocks == nil {
		return nil, invalidProjection()
	}
	var story struct {
		Controlled string `json:"controlled_id"`
	}
	var cognition struct {
		Scope struct {
			Actor      string
			Generation *uint64
		}
	}
	var profiles []actionProfile
	var state actionState
	var building actionBuilding
	var views []actionView
	fields := map[string]any{"story": &story, "narrator": &state, "profiles": &profiles, "building": &building, "cognition": &cognition}
	for _, block := range blocks {
		switch block.Kind {
		case "patch", "base":
			return nil, invalidProjection()
		case "perceptions":
			var view actionView
			if json.Unmarshal(block.Value, &view) != nil {
				return nil, invalidProjection()
			}
			views = append(views, view)
		default:
			if dst, ok := fields[block.Kind]; ok {
				if dst == nil || json.Unmarshal(block.Value, dst) != nil {
					return nil, invalidProjection()
				}
				fields[block.Kind] = nil
			}
		}
	}
	actor := state.Controlled
	if actor == "" {
		actor = story.Controlled
	}
	if !projectionID.MatchString(actor) || (story.Controlled != "" && story.Controlled != actor) {
		return nil, invalidProjection()
	}
	person, ok := state.Characters[actor]
	if !ok {
		return nil, invalidProjection()
	}
	p := actionProjection{Actor: actor, Options: make(operations.Options)}
	if scope := cognition.Scope; scope.Actor == actor && scope.Generation != nil && *scope.Generation > 0 {
		p.Generation = scope.Generation
	}
	var own actionView
	for _, view := range views {
		if !slices.Contains(view.Observers, actor) {
			continue
		}
		if own.Observers != nil || (person.Spatial.Scene != "" && view.Scene != person.Spatial.Scene) {
			return nil, invalidProjection()
		}
		own = view
	}
	names := make(map[string]actionProfile)
	for _, profile := range profiles {
		names[profile.ID] = profile
	}
	for id := range own.People {
		other, ok := state.Characters[id]
		if !ok || other.Inventory == nil || id == actor || (other.Spatial.Scene != "" && other.Spatial.Scene != own.Scene) {
			continue
		}
		identity := names[id].Identity
		p.add("recipients", id, identity.Name, identity.Aliases)
	}
	for _, id := range person.Inventory {
		if item, ok := state.Items[id]; ok {
			p.add("inventory", id, item.Name, nil)
		}
	}
	if _, enabled := building.Actions["building.Prepare"]; enabled {
		for _, id := range building.Sources {
			if label, ok := own.Details[id]; ok {
				p.add("devices", id, label, nil)
			}
		}
		for _, id := range building.Recipes {
			p.add("recipes", id, id, nil)
		}
		for id, item := range state.Items {
			_, seen := own.Items[id]
			_, material := state.Components["item:"+id]["reality.Material"]
			if material && (seen || slices.Contains(person.Inventory, id)) {
				p.add("materials", id, item.Name, nil)
			}
		}
	}
	for source, list := range p.Options {
		slices.SortFunc(list, func(a, b operations.Choice) int { return strings.Compare(a.ID, b.ID) })
		p.Options[source] = slices.CompactFunc(list, func(a, b operations.Choice) bool { return a.ID == b.ID })
	}
	return json.Marshal(p)
}

func (p actionProjection) add(source, id, label string, aliases []string) {
	if !projectionID.MatchString(id) {
		return
	}
	if label == "" {
		label = id
	}
	p.Options[source] = append(p.Options[source], operations.Choice{Candidate: contracts.Candidate{ID: id, Label: label}, Aliases: aliases})
}
