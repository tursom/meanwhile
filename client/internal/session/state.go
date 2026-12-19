package session

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
)

type object = map[string]any

func Key(parts ...string) string {
	b, _ := json.Marshal(parts)
	return fmt.Sprintf("%x", sha256.Sum256(b))
}

type State struct {
	Credentials  map[string]string
	Focus        object
	Lens         string
	Snapshot     object
	Draft        *Draft
	QueryPending object
	Management   object
}

type Step struct {
	Command object
	Purpose string
	Confirm bool
}

type Draft struct {
	Status, ID, Instance, Lock string
	Revision                   json.Number
	Steps                      []Step
	Purpose, Credential        string
	Confirm                    bool
	Approval                   string `json:"approval,omitempty"`
	Pending, Receipt           object
	Preview                    bool
}

const (
	Editing    = "Editing"
	Previewed  = "Previewed"
	Submitting = "Submitting"
	Unknown    = "Unknown"
	Suspended  = "Suspended"
	Committed  = "Committed"
	Stale      = "Stale"
)

func (d *Draft) Locked() bool {
	return d != nil && (d.Status == Submitting || d.Status == Unknown || d.Status == Suspended)
}

func (d *Draft) Commands() []any {
	result := make([]any, len(d.Steps))
	for i, s := range d.Steps {
		result[i] = s.Command
	}
	return result
}
