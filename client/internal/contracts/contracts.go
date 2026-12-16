// Package contracts contains only the values exchanged by the CLI modules.
package contracts

import "encoding/json"

type EntityRef struct {
	Domain     string  `json:"domain"`
	ID         string  `json:"id"`
	Generation *uint64 `json:"generation,omitempty"`
	Source     string  `json:"source"`
	Producer   string  `json:"producer,omitempty"`
}

const (
	Valid       = "valid"
	Invalidated = "invalidated"
)

type CompiledAction struct {
	ID        string          `json:"id"`
	Operation string          `json:"operation"`
	Status    string          `json:"status"`
	Payload   json.RawMessage `json:"payload"`
	Refs      []EntityRef     `json:"refs"`
	Produces  []EntityRef     `json:"produces,omitempty"`
}

type OpaqueEnvelope = json.RawMessage

type Inquiry struct {
	ID      string   `json:"id"`
	Prompt  string   `json:"prompt"`
	Options []string `json:"options"`
	Answer  string   `json:"answer,omitempty"`
}

type Candidate struct {
	ID    string `json:"id"`
	Label string `json:"label"`
}

type DiagnosticEvent struct {
	Code       string      `json:"code"`
	Arg        string      `json:"arg,omitempty"`
	Candidates []Candidate `json:"candidates,omitempty"`
}

func (e *DiagnosticEvent) Error() string { return e.Code }
