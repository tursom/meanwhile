// Package operations binds command arguments against an explicit, scoped catalog.
// Sources and target paths are opaque to this package.
package operations

import (
	"fmt"
	"slices"
	"strconv"
	"strings"

	"story/internal/contracts"
)

type Descriptor struct {
	Name, Type, Summary, IDPrefix string
	Args                          []Argument
	Produces                      []Output
}

type Argument struct{ Name, Source, Target, Help string }
type Output struct{ Target, Domain string }

type Choice struct {
	contracts.Candidate
	Aliases []string `json:"aliases,omitempty"`
}

type Options map[string][]Choice

func (d Descriptor) Argument(name string) (Argument, bool) {
	for _, a := range d.Args {
		if a.Name == name {
			return a, true
		}
	}
	return Argument{}, false
}

// Parse accepts partial argument sets for updates. Compile enforces completeness.
func (d Descriptor) Parse(args []string) (map[string]string, error) {
	values := make(map[string]string)
	for len(args) > 0 {
		flag, ok := strings.CutPrefix(args[0], "--")
		name, value, inline := strings.Cut(flag, "=")
		if _, known := d.Argument(name); !ok || !known {
			return nil, &contracts.DiagnosticEvent{Code: "UNKNOWN_ARGUMENT"}
		}
		if _, seen := values[name]; seen {
			return nil, &contracts.DiagnosticEvent{Code: "DUPLICATE_ARGUMENT", Arg: name}
		}
		args = args[1:]
		if !inline && len(args) > 0 && !strings.HasPrefix(args[0], "--") {
			value, args = args[0], args[1:]
		}
		if value == "" {
			return nil, &contracts.DiagnosticEvent{Code: "MISSING_ARGUMENT", Arg: name}
		}
		values[name] = value
	}
	return values, nil
}

// Resolve never uses substring, similarity or the first of several matches.
// An explicit ID takes precedence over another choice's display name.
func Resolve(arg, value string, choices []Choice) (string, error) {
	var matches []contracts.Candidate
	for _, c := range choices {
		if value != "" && c.ID == value {
			return c.ID, nil
		}
		if value != "" && (c.Label == value || slices.Contains(c.Aliases, value)) {
			matches = append(matches, c.Candidate)
		}
	}
	if len(matches) == 1 {
		return matches[0].ID, nil
	}
	if len(matches) > 1 {
		return "", &contracts.DiagnosticEvent{Code: "AMBIGUOUS_REFERENCE", Arg: arg, Candidates: matches}
	}
	code := "UNKNOWN_REFERENCE"
	if value == "" {
		code = "MISSING_ARGUMENT"
	}
	for _, c := range choices {
		matches = append(matches, c.Candidate)
	}
	return "", &contracts.DiagnosticEvent{Code: code, Arg: arg, Candidates: matches}
}

// Compile returns canonical IDs keyed by descriptor targets, never raw input.
func (d Descriptor) Compile(values map[string]string, options Options) (map[string]string, error) {
	for key := range values {
		if _, ok := d.Argument(key); !ok {
			return nil, &contracts.DiagnosticEvent{Code: "UNKNOWN_ARGUMENT"}
		}
	}
	bound := make(map[string]string, len(d.Args))
	for _, a := range d.Args {
		id, err := Resolve(a.Name, values[a.Name], options[a.Source])
		if err != nil {
			return nil, err
		}
		bound[a.Target] = id
	}
	return bound, nil
}

func (d Descriptor) Available(options Options) bool {
	for _, a := range d.Args {
		if len(options[a.Source]) == 0 {
			return false
		}
	}
	return true
}

func (d Descriptor) Help(options Options) string {
	var b strings.Builder
	fmt.Fprintf(&b, "%s · %s\n%s", d.Type, d.Summary, d.Name)
	for _, a := range d.Args {
		fmt.Fprintf(&b, " --%s <%s>", a.Name, a.Help)
	}
	for _, a := range d.Args {
		fmt.Fprintf(&b, "\n  --%s：", a.Name)
		choices := options[a.Source]
		if len(choices) == 0 {
			b.WriteString("暂无候选")
		}
		for i, c := range choices {
			if i > 0 {
				b.WriteString("、")
			}
			b.WriteString(c.ID)
			if c.Label != "" && c.Label != c.ID {
				fmt.Fprintf(&b, " (%s)", strconv.Quote(c.Label))
			}
		}
	}
	return b.String()
}
