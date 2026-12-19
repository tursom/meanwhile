package coerce

import (
	"encoding/json"
	"math"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func fixture(t *testing.T, s string) map[string]any {
	t.Helper()
	var m map[string]any
	d := json.NewDecoder(strings.NewReader(s))
	d.UseNumber()
	if err := d.Decode(&m); err != nil {
		t.Fatal(err)
	}
	return m
}

func assertWire(t *testing.T, v any, want string) {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(fixture(t, string(b)), fixture(t, want)) {
		t.Fatalf("got %s, want %s", b, want)
	}
}

func TestArgs(t *testing.T) {
	params := fixture(t, `{"params":[
		{"name":"subject","type":"ref(node)","required":true,"bound_value":{"t":"ref","v":{"origin":"persistent","scope":"s","id":{"kind":"node","id":"old"}}}},
		{"name":"count","type":"int","min":9007199254740993,"max":9223372036854775807},
		{"name":"flag","type":"bool","bound_value":{"t":"bool","v":false}},
		{"name":"mode","type":"optional(demo.Mode)","enum_values":["A","B"]},
		{"name":"text","type":"str","bound_value":null},
		{"name":"ratio","type":"float","min":-1,"max":2},
		{"name":"other","type":"optional(str)","required":false}
	]}`)["params"].([]any)
	words := []string{"count=9007199254740993", "mode=B", "subject=new", "text=a=b c", "ratio=1.5e-1"}
	got, err := Args(params, words, []string{"s"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	assertWire(t, got, `{
		"subject":{"t":"ref","v":{"origin":"persistent","scope":"s","id":{"kind":"node","id":"new"}}},
		"count":{"t":"int","v":9007199254740993}, "flag":{"t":"bool","v":false},
		"mode":{"t":"str","v":"B"},"text":{"t":"str","v":"a=b c"},
		"ratio":{"t":"float","v":0.15},"other":{"t":"null"}
	}`)
	assertWire(t, params[0].(map[string]any)["bound_value"], `{"t":"ref","v":{"origin":"persistent","scope":"s","id":{"kind":"node","id":"old"}}}`)
}

func TestNestedAndExactLiterals(t *testing.T) {
	params := []any{
		map[string]any{"name": "labels", "type": "list(optional(str))"},
		map[string]any{"name": "items", "type": "optional(list(int))", "bound_value": map[string]any{"t": "list", "v": []any{}}},
		map[string]any{"name": "price", "type": "decimal"},
		map[string]any{"name": "rate", "type": "rational"},
	}
	got, err := Args(params, []string{`labels=["null",null]`, "items=null", "price=-42949672.97", "rate=0/1"}, nil, nil)
	if err != nil {
		t.Fatal(err)
	}
	assertWire(t, got, `{
		"labels":{"t":"list","v":[{"t":"str","v":"null"},{"t":"null"}]},
		"items":{"t":"null"},
		"price":{"t":"decimal","v":{"coeff":[-1,[1,1]],"scale":-2}},
		"rate":{"t":"rational","v":[[0,[]],[1,[1]]]}
	}`)
}

func TestArgsRejects(t *testing.T) {
	for _, tc := range []struct {
		typ   string
		words []string
		want  string
	}{
		{"str", nil, "x="}, {"str", []string{"x"}, "="},
		{"str", []string{"z=v"}, "z"}, {"str", []string{"x=1", "x=2"}, "重复"},
		{"str", []string{"x= {\"t\":\"str\"}"}, "@file"},
		{"int", []string{"x=1.0"}, "int"}, {"int", []string{"x=9223372036854775808"}, "int"},
		{"int", []string{"x=-9223372036854775809"}, "int"},
		{"float", []string{"x=NaN"}, "float"}, {"float", []string{"x=-Inf"}, "float"},
		{"float", []string{"x=1e309"}, "float"}, {"float", []string{"x=0x1p2"}, "float"},
		{"bool", []string{"x=1"}, "true"}, {"bool", []string{"x=True"}, "false"},
		{"optional(demo.Enum)", []string{"x=unknown"}, "allowed"},
		{"list(demo.Enum)", []string{`x=["allowed","bad"]`}, "[1]"},
		{"list(str)", []string{`x=[{"t":"str","v":"a"}]`}, "@file"},
		{"ref(edge)", []string{"x=abc"}, "scope:id"},
		{"unknown", []string{"x=unknown"}, "unknown"},
		{"rational", []string{"x=1/0"}, "rational"}, {"decimal", []string{"x=1e9999999999"}, "decimal"},
	} {
		p := map[string]any{"name": "x", "type": tc.typ, "required": true}
		if strings.Contains(tc.typ, "demo.Enum") {
			p["enum_values"] = []string{"allowed"}
		}
		got, err := Args([]any{p}, tc.words, []string{"s", "other"}, nil)
		if err == nil || got != nil || !strings.Contains(err.Error(), tc.want) {
			t.Errorf("%s %q: got %v, %v; want error containing %q", tc.typ, tc.words, got, err, tc.want)
		}
	}
	if _, err := Args([]any{map[string]any{"name": "token", "type": "str"}}, []string{"token=x"}, nil, nil); err == nil {
		t.Fatal("accepted token parameter")
	}
}

func TestExactBounds(t *testing.T) {
	for _, tc := range []struct{ typ, bad, good string }{
		{"int", "9007199254740992", "9223372036854775807"},
		{"float", "9007199254740992", "9007199254740994"},
		{"float", "9223372036854775808", "1e16"},
		{"decimal", "9007199254740992.99", "9007199254740993.00"},
		{"rational", "18014398509481985/2", "18014398509481986/2"},
	} {
		p := map[string]any{"name": "x", "type": tc.typ, "min": json.Number("9007199254740993"), "max": int64(math.MaxInt64)}
		if _, err := Args([]any{p}, []string{"x=" + tc.bad}, nil, nil); err == nil {
			t.Errorf("%s accepted out-of-range %s", tc.typ, tc.bad)
		}
		if _, err := Args([]any{p}, []string{"x=" + tc.good}, nil, nil); err != nil {
			t.Errorf("%s rejected %s: %v", tc.typ, tc.good, err)
		}
	}
}

func TestRef(t *testing.T) {
	for _, tc := range []struct {
		raw, kind string
		scopes    []string
		want      string
	}{
		{"n", "node", []string{"s"}, `{"origin":"persistent","scope":"s","id":{"kind":"node","id":"n"}}`},
		{"b:e:1", "edge", []string{"a", "b"}, `{"origin":"persistent","scope":"b","id":{"kind":"edge","id":"e:1"}}`},
		{"n", "node", nil, ""}, {"n", "node", []string{"a", "b"}, ""},
		{"a:", "node", []string{"a"}, ""}, {":x", "node", nil, ""},
		{"s:n", "any", []string{"s"}, ""}, {"b:n", "node", []string{"a"}, ""},
	} {
		got, err := Ref(tc.raw, tc.kind, tc.scopes)
		if tc.want == "" {
			if err == nil {
				t.Errorf("accepted %q %s %v", tc.raw, tc.kind, tc.scopes)
			}
		} else if err != nil {
			t.Fatal(err)
		} else {
			assertWire(t, got, tc.want)
		}
	}
}

func TestQueryParams(t *testing.T) {
	studio := fixture(t, `{
		"ops":{"queries":{"p.Q":{"id":"ref","other":"ref(node)","mode":"p.Mode","count":"int","empty":"optional(bool)","maybe":"int","wrong":"ref(edge)"}},"actions":{"p.A":{}}},
		"views":{"p.V":{"modes":"optional(list(optional(p.Mode)))"}},
		"enums":{"p.Mode":{"open":true,"values":["on","off"]}},
		"guide":{"query_aliases":{"q":"p.Q","v":"p.V"},"focus":{
			"id":{"type":"optional(ref(node))"},"count":{"type":"int"},"mode":{"type":"p.Other"},
			"empty":{"type":"optional(bool)"},"maybe":{"type":"optional(int)"},"wrong":{"type":"ref(edge)"}
		}}
	}`)
	bindings := fixture(t, `{
		"id":{"t":"ref","v":{"origin":"persistent","scope":"s","id":{"kind":"node","id":"n"}}},
		"mode":{"t":"str","v":"on"},"count":{"t":"int","v":3},"maybe":{"t":"null"},"empty":{"t":"null"},
		"wrong":{"t":"ref","v":{"origin":"persistent","scope":"s","id":{"kind":"node","id":"n"}}}
	}`)
	op, params, err := QueryParams(studio, "q", bindings)
	if err != nil || op != "p.Q" || len(params) != 7 {
		t.Fatalf("%s %v %v", op, params, err)
	}
	for _, item := range params {
		p := item.(map[string]any)
		name := p["name"].(string)
		want := name == "id" || name == "count" || name == "empty"
		if (p["bound_value"] != nil) != want {
			t.Errorf("unexpected binding: %v", p)
		}
	}
	got, err := Args(params, []string{"count=4", "other=x", "mode=off", "maybe=1", "wrong=y"}, []string{"s"}, nil)
	if err != nil {
		t.Fatal(err)
	}
	assertWire(t, got["count"], `{"t":"int","v":4}`)
	assertWire(t, got["wrong"], `{"t":"ref","v":{"origin":"persistent","scope":"s","id":{"kind":"edge","id":"y"}}}`)
	for _, name := range []string{"p.V", "v"} {
		op, params, err := QueryParams(studio, name, nil)
		if err != nil || op != "p.V" {
			t.Fatalf("%s %v", op, err)
		}
		if _, err := Args(params, []string{`modes=["unknown"]`}, nil, nil); err == nil {
			t.Fatal("open enum accepted an unknown value")
		}
		got, err := Args(params, []string{`modes=["off",null]`}, nil, nil)
		if err != nil {
			t.Fatal(err)
		}
		assertWire(t, got, `{"modes":{"t":"list","v":[{"t":"str","v":"off"},{"t":"null"}]}}`)
	}
	for _, name := range []string{"Q", "p.A", "missing"} {
		if _, _, err := QueryParams(studio, name, bindings); err == nil {
			t.Errorf("accepted %s", name)
		}
	}
}

func TestArgumentSources(t *testing.T) {
	path := filepath.Join(t.TempDir(), "input")
	if err := os.WriteFile(path, []byte("@other\nline two\n"), 0600); err != nil {
		t.Fatal(err)
	}
	params := []any{map[string]any{"name": "a", "type": "str"}, map[string]any{"name": "b", "type": "list(int)"}}
	got, err := Args(params, []string{"a=@" + path, "b=@-"}, nil, strings.NewReader(`{"t":"list","v":[{"t":"int","v":9007199254740993}]}`))
	if err != nil {
		t.Fatal(err)
	}
	assertWire(t, got, `{"a":{"t":"str","v":"@other\nline two\n"},"b":{"t":"list","v":[{"t":"int","v":9007199254740993}]}}`)
	if _, err := Args(params, []string{"a=@-", "b=@-"}, nil, strings.NewReader("[]")); err == nil {
		t.Fatal("read stdin twice")
	}
	for _, s := range []string{`{"t":"str","v":"oops"}`, `{"t":"list","v":[1]}`, `[1.2]`, `{"t":"list","v":[]} {}`} {
		if _, err := Args(params[1:], []string{"b=@-"}, nil, strings.NewReader(s)); err == nil {
			t.Errorf("accepted %s", s)
		}
	}
}

func TestReply(t *testing.T) {
	for raw, want := range map[string]string{
		"true": `{"t":"bool","v":true}`, "null": `{"t":"null"}`, "yes": `{"t":"str","v":"yes"}`,
		"-9223372036854775808": `{"t":"int","v":-9223372036854775808}`, "1.25e1": `{"t":"float","v":12.5}`, "-0.0": `{"t":"float","v":0}`,
	} {
		got, err := Reply(raw, nil)
		if err != nil {
			t.Fatal(err)
		}
		assertWire(t, got, want)
	}
	const tagged = `{"t":"map","v":{"items":{"t":"list","v":[{"t":"int","v":9007199254740993},{"t":"null"}]}}}`
	path := filepath.Join(t.TempDir(), "reply.json")
	if err := os.WriteFile(path, []byte(tagged), 0600); err != nil {
		t.Fatal(err)
	}
	for _, raw := range []string{"@-", "@" + path} {
		got, err := Reply(raw, strings.NewReader(tagged))
		if err != nil {
			t.Fatal(err)
		}
		if !reflect.DeepEqual(got, fixture(t, tagged)) {
			t.Fatalf("lost json.Number: %#v", got)
		}
	}
	for _, raw := range []string{tagged, "1e309", "NaN", "9223372036854775808", "@-", "@" + path + ".absent"} {
		if _, err := Reply(raw, nil); err == nil {
			t.Errorf("accepted %q", raw)
		}
	}
	for _, s := range []string{`null`, `true`, `plain`, `{"t":"unknown","v":1}`, `{"t":"null","v":1}`, `{"t":"null"} null`,
		`{"t":"int","v":1.5}`, `{"t":"float","v":"2"}`, `{"t":"float","v":1e999}`, `{"t":"bool","v":0}`,
		`{"t":"str","v":"ok","extra":false}`, `{"t":"list","v":[{"t":"int","v":9223372036854775808}]}`,
		`{"t":"map","v":{"token":{"t":"str","v":"x"}}}`, `{"t":"ref","v":{"origin":"persistent","scope":"s","id":"n"}}`,
		`{"t":"rational","v":[[1,[1]],[0,[]]]}`, `{"t":"decimal","v":{"coeff":[1,[4294967296]],"scale":0}}`,
	} {
		if _, err := Reply("@-", strings.NewReader(s)); err == nil {
			t.Errorf("accepted %s", s)
		}
	}
}
