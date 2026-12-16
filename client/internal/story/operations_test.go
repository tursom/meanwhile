package story

import (
	"bytes"
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"

	"story/internal/contracts"
)

var giveArgs = strings.Fields("give --item traveler_gear_0 --to keeper")
var prepareArgs = strings.Fields("prepare --device brewer --ingredient grounds --recipe brew")

func editAction(t *testing.T, p json.RawMessage, before []contracts.CompiledAction, args []string, patch string) []contracts.CompiledAction {
	t.Helper()
	snapshot, _ := json.Marshal(before)
	next, text, err := Action(p, before, args, []byte(patch))
	if err != nil || next == nil || text == "" {
		t.Fatalf("%v: %s %v", args, text, err)
	}
	if after, _ := json.Marshal(before); !bytes.Equal(snapshot, after) {
		t.Fatal("input mutated")
	}
	return next
}

func TestActionHelpAndShow(t *testing.T) {
	p := projectFixture(t, kitchenMaterial)
	a := editAction(t, p, nil, prepareArgs, "")
	for _, args := range [][]string{nil, {"--help"}, {"add", "--help"}, {"prepare", "--help"}, {"show"}, {"show", a[0].ID}, {"update", a[0].ID, "--help"}} {
		next, text, err := Action(p, a, args, nil)
		if next != nil || err != nil || strings.Contains(text, "inventory.Give") {
			t.Fatal(args, text, err)
		}
		if len(args) == 0 || args[0] == "--help" || args[0] == "add" {
			if !strings.Contains(text, "draft action prepare --help") || strings.Contains(text, "brewer") {
				t.Fatal(text)
			}
			continue
		}
		if args[0] == "prepare" && !strings.Contains(text, "draft action "+strings.Join(prepareArgs, " ")) {
			t.Fatal(text)
		}
		for _, word := range []string{"prepare", "--device", "brewer", "grounds", "brew", "咖啡粉"} {
			if !strings.Contains(text, word) {
				t.Fatal(args, text, word)
			}
		}
	}
}

func TestGiveCompile(t *testing.T) {
	p := projectFixture(t, herbalistMaterial)
	for _, args := range [][]string{giveArgs, strings.Fields("add give --to 安娜 --item 蓝皮书"), strings.Fields("give --item=蓝皮书 --to=Anna")} {
		a := editAction(t, p, nil, args, "")[0]
		var got actionPayload
		want := actionPayload{ID: a.ID, Type: "inventory.Give", Roles: map[string]string{"actor": "character:traveler", "item": "item:traveler_gear_0", "recipient": "character:keeper"}, Params: map[string]string{}}
		if !strings.HasPrefix(a.ID, "give_") || a.Operation != "give" || a.Status != contracts.Valid || json.Unmarshal(a.Payload, &got) != nil || !reflect.DeepEqual(got, want) {
			t.Fatal(string(a.Payload))
		}
		if len(a.Refs) != 3 || a.Refs[0].Generation == nil || *a.Refs[0].Generation != 1 || a.Refs[1].ID != "traveler_gear_0" || a.Refs[2].ID != "keeper" || len(a.Produces) != 0 {
			t.Fatal(a.Refs)
		}
		if text := Describe(p, a); !strings.Contains(text, "安娜") || !strings.Contains(text, "蓝皮书") {
			t.Fatal(text)
		}
	}
}

func TestPrepareCompile(t *testing.T) {
	p := projectFixture(t, kitchenMaterial)
	first := editAction(t, p, nil, prepareArgs, "")
	a := first[0]
	var got actionPayload
	if json.Unmarshal(a.Payload, &got) != nil || got.Type != "building.Prepare" || got.ID != a.ID || len(a.Produces) != 2 || len(a.Refs) != 4 {
		t.Fatal(string(a.Payload))
	}
	if !reflect.DeepEqual(got.Roles, map[string]string{"actor": "character:player", "ingredient": "item:grounds"}) || got.Params["detail"] != "brewer" || got.Params["recipe"] != "brew" || got.Params["item"] == got.Params["product"] {
		t.Fatal(got)
	}
	for i, field := range []string{"item", "product"} {
		ref := a.Produces[i]
		if ref.ID == "" || ref.Domain != "item" || ref.Producer != a.ID || got.Params[field] != ref.ID {
			t.Fatal(ref)
		}
	}
	patched := editAction(t, p, first, []string{"patch", a.ID}, `{"params":{"recipe":"brew"},"roles":{"ingredient":"item:grounds"}}`)
	if !reflect.DeepEqual(patched, first) {
		t.Fatal("unstable allocation")
	}
	empty := editAction(t, p, first, []string{"remove", a.ID}, "")
	if len(empty) != 0 {
		t.Fatal(empty)
	}
	second := editAction(t, p, empty, prepareArgs, "")[0]
	if a.ID == second.ID || a.Produces[0].ID == second.Produces[0].ID {
		t.Fatal("reused ID")
	}
}

func TestActionEditAndAmbiguity(t *testing.T) {
	material := strings.NewReplacer(`"people":{`, `"people":{"twin":"",`, `"characters":{`, `"characters":{"twin":{"inventory":[]},`, `"profiles","value":[`, `"profiles","value":[{"instance_id":"twin","identity":{"name":"安娜"}},`).Replace(herbalistMaterial)
	p := projectFixture(t, material)
	first := editAction(t, p, nil, giveArgs, "")
	id := first[0].ID
	second := editAction(t, p, first, []string{"update", id, "--to", "twin"}, "")
	if second[0].ID != id || !strings.Contains(string(second[0].Payload), "character:twin") {
		t.Fatal(second)
	}
	for _, patch := range []string{`{"to":"keeper"}`, `{"roles":{"recipient":"character:keeper"}}`} {
		if next := editAction(t, p, second, []string{"patch", id}, patch); !reflect.DeepEqual(next, first) {
			t.Fatal(next)
		}
	}
	var diag *contracts.DiagnosticEvent
	if next, _, err := Action(p, first, []string{"update", id, "--to", "安娜"}, nil); next != nil || !errors.As(err, &diag) || diag.Code != "AMBIGUOUS_REFERENCE" || diag.Arg != "to" || len(diag.Candidates) != 2 || diag.Candidates[0].ID != "keeper" {
		t.Fatal(err)
	}
	for _, patch := range []string{`null`, `{}`, `{"to":false}`, `{"to":"keeper","to":"twin"}`, `{"to":"keeper","roles":{"recipient":"character:twin"}}`, `{"roles":{"actor":"character:twin"}}`, `{"params":{"product":"new"}}`, `{"id":"x"}`, `{"type":"x"}`, `{"ticket":"x"}`, `{"to":"安"}`} {
		if next, _, err := Action(p, first, []string{"patch", id}, []byte(patch)); err == nil || next != nil {
			t.Fatal(patch)
		}
	}
	for _, args := range [][]string{{"add", "remove", id}, {"update", id}, {"remove", "unknown"}, {"give", "--actor", "keeper"}, {"give"}, prepareArgs, {"give", "--item", "书", "--to", "keeper"}} {
		if next, _, err := Action(p, first, args, nil); err == nil || next != nil {
			t.Fatal(args)
		}
	}
}

func TestRemoveInvalidatesDependentActions(t *testing.T) {
	p := projectFixture(t, kitchenMaterial)
	a := editAction(t, p, nil, prepareArgs, "")
	a = append(a, contracts.CompiledAction{ID: "next", Status: contracts.Valid, Refs: a[0].Produces}, contracts.CompiledAction{ID: "last", Status: contracts.Valid, Refs: []contracts.EntityRef{{Producer: "next"}}})
	next := editAction(t, p, a, []string{"remove", a[0].ID}, "")
	if len(next) != 2 || next[0].Status != contracts.Invalidated || next[1].Status != contracts.Invalidated {
		t.Fatal(next)
	}
}
