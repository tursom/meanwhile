package operations

import (
	"errors"
	"strings"
	"testing"

	"story/internal/contracts"
)

func TestExactScopedResolution(t *testing.T) {
	choices := []Choice{
		{Candidate: contracts.Candidate{ID: "a", Label: "同名"}, Aliases: []string{"Alias", "b"}},
		{Candidate: contracts.Candidate{ID: "b", Label: "同名"}},
		{Candidate: contracts.Candidate{ID: "c", Label: "其他"}},
	}
	for input, id := range map[string]string{"a": "a", "Alias": "a", "b": "b", "其他": "c"} {
		if got, err := Resolve("key", input, choices); err != nil || got != id {
			t.Fatal(input, got, err)
		}
	}
	for input, code := range map[string]string{"同名": "AMBIGUOUS_REFERENCE", "同": "UNKNOWN_REFERENCE", "alias": "UNKNOWN_REFERENCE", "": "MISSING_ARGUMENT"} {
		var event *contracts.DiagnosticEvent
		id, err := Resolve("key", input, choices)
		if id != "" || !errors.As(err, &event) || event.Arg != "key" || event.Code != code {
			t.Fatal(input, id, err)
		}
		if input == "同名" && len(event.Candidates) != 2 {
			t.Fatal(event.Candidates)
		}
	}
}

func TestDescriptor(t *testing.T) {
	d := Descriptor{Name: "select", Args: []Argument{{Name: "key", Source: "keys", Target: "x", Help: "键"}}}
	options := Options{"keys": {{Candidate: contracts.Candidate{ID: "a", Label: "A\nB"}}}}
	if d.Available(nil) || !d.Available(options) || !strings.Contains(d.Help(options), `"A\nB"`) {
		t.Fatal(d.Help(options))
	}
	for _, argv := range [][]string{{"key", "a"}, {"--key"}, {"--key", "--key"}, {"--key="}, {"--key=a", "--key=a"}, {"--other", "a"}} {
		if _, err := d.Parse(argv); err == nil {
			t.Fatal(argv)
		}
	}
	for _, argv := range [][]string{{"--key=a"}, {"--key", "A\nB"}} {
		args, err := d.Parse(argv)
		if err != nil {
			t.Fatal(err)
		}
		values, err := d.Compile(args, options)
		if err != nil || values["x"] != "a" {
			t.Fatal(values, err)
		}
	}
	for _, values := range []map[string]string{nil, {"key": "a", "extra": "a"}} {
		if _, err := d.Compile(values, options); err == nil {
			t.Fatal(values)
		}
	}
}
