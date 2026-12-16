package story

import (
	"bytes"
	"encoding/json"
	"os"
	"strings"
	"testing"
)

// Reduced from IsolatedHTTP GET /context?mode=full, Story-Guide: 1, seed 19.
// Set STORY_TEST_{HERBALIST,KITCHEN}_MATERIAL to the complete material arrays
// to compare live disposable fixtures without storing their prose or secrets.
const herbalistMaterial = `[
 {"kind":"profiles","value":[{"instance_id":"keeper","identity":{"name":"安娜","aliases":["Anna"]}}]},
 {"kind":"cognition","value":{"scope":{"actor":"traveler","generation":1}}},
 {"kind":"perceptions","value":{"observers":["traveler","keeper"],"people":{"keeper":""}}},
 {"kind":"narrator","value":{"controlled_id":"traveler","characters":{"traveler":{"inventory":["traveler_gear_0"]},"keeper":{"inventory":[]}},"items":{"traveler_gear_0":{"name":"蓝皮书"}}}}
]`

const kitchenMaterial = `[
 {"kind":"building","value":{"sources":["brewer"],"actions":{"building.Prepare":"actor,ingredient + params: detail,item,recipe,product"},"recipes":["brew"]}},
 {"kind":"cognition","value":{"scope":{"actor":"player","generation":1}}},
 {"kind":"perceptions","value":{"observers":["player"],"details":{"brewer":"台面上有一台带透明水箱的咖啡机。"}}},
 {"kind":"narrator","value":{"controlled_id":"player","characters":{"player":{"inventory":["grounds"]}},"items":{"grounds":{"name":"咖啡粉"}},"components":{"item:grounds":{"reality.Material":{"kind":"咖啡粉","portions":2}}}}}
]`

func projectFixture(t *testing.T, material string) json.RawMessage {
	t.Helper()
	p, err := Project(json.RawMessage(material))
	if err != nil {
		t.Fatal(err)
	}
	return p
}

func TestProjectionRealMaterial(t *testing.T) {
	for story, fixture := range map[string]string{"HERBALIST": herbalistMaterial, "KITCHEN": kitchenMaterial} {
		t.Run(story, func(t *testing.T) {
			reduced := projectFixture(t, fixture)
			if raw := os.Getenv("STORY_TEST_" + story + "_MATERIAL"); raw != "" {
				if full := projectFixture(t, raw); !bytes.Equal(reduced, full) {
					t.Fatal("reduced projection differs from live full projection")
				}
			}
			if !bytes.Contains(reduced, []byte(`"generation":1`)) {
				t.Fatalf("missing generation: %s", reduced)
			}
		})
	}
}

func TestProjectionScope(t *testing.T) {
	p := projectFixture(t, `[
	 {"kind":"story","value":{"controlled_id":"self"}},
	 {"kind":"lore","value":["private lore"]},
	 {"kind":"profiles","value":[{"instance_id":"remote","identity":{"name":"private"}}]},
	 {"kind":"perceptions","value":{"observers":["remote"],"people":{"remote":"private"},"details":{"secret":"private"}}},
	 {"kind":"perceptions","value":{"observers":["self"],"scene":"room","people":{"self":"","other":"private","incapable":""},"details":{"unlisted":"private"},"items":{"local":""}}},
	 {"kind":"building","value":{"sources":["secret"],"actions":{"building.Prepare":""},"recipes":["brew"]}},
	 {"kind":"narrator","value":{"characters":{"self":{"inventory":[]},"remote":{"inventory":["hidden"]},"other":{"inventory":[]},"incapable":{}},
	 "items":{"hidden":{"name":"private"},"local":{"name":"可见"}},"components":{"item:local":{"reality.Material":{}},"item:hidden":{"reality.Material":{}}},"memory":"private"}}
	]`)
	for _, s := range []string{"private", "hidden", "remote", "secret", "incapable", "unlisted"} {
		if strings.Contains(string(p), s) {
			t.Fatalf("unexpected %q in %s", s, p)
		}
	}
	if !strings.Contains(string(p), "可见") || !strings.Contains(string(p), "other") {
		t.Fatal(string(p))
	}
}

func TestProjectionRejectsUncertainMaterial(t *testing.T) {
	for _, raw := range []string{"null", "{}", "[]", `[{"kind":"patch"}]`,
		strings.Replace(herbalistMaterial, "[", `[{"kind":"story","value":{"controlled_id":"keeper"}},`, 1),
		strings.Replace(herbalistMaterial, "[", `[{"kind":"perceptions","value":{"observers":["traveler"]}},`, 1),
		strings.Replace(herbalistMaterial, "[", `[{"kind":"narrator","value":{}},`, 1)} {
		if p, err := Project([]byte(raw)); err == nil || p != nil {
			t.Fatalf("accepted %s", raw)
		}
	}
}
