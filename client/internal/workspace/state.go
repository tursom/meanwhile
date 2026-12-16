// Package workspace owns local revisions. Only the domain adapter interprets
// content, projections, inquiry details and the serialized business request.
package workspace

import (
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"slices"
	"time"

	"story/internal/contracts"
)

const (
	Editing    = "editing"
	Awaiting   = "awaiting_reply"
	Reviewed   = "reviewed"
	Stale      = "stale"
	Submitting = "submitting"
	Unknown    = "submit_unknown"
	Committed  = "committed"
)

type Frozen struct {
	ID      string          `json:"request_id"`
	At      time.Time       `json:"at"`
	Payload json.RawMessage `json:"payload"`
}

type State struct {
	Schema     int                        `json:"schema"`
	Key        string                     `json:"key"`
	UID        string                     `json:"uid"`
	Sequence   uint64                     `json:"sequence"`
	Revision   uint64                     `json:"revision"`
	Phase      string                     `json:"phase"`
	Base       string                     `json:"base,omitempty"`
	Projection json.RawMessage            `json:"projection,omitempty"`
	Content    json.RawMessage            `json:"content,omitempty"`
	Actions    []contracts.CompiledAction `json:"actions,omitempty"`
	Envelope   contracts.OpaqueEnvelope   `json:"envelope,omitempty"`
	Pending    []contracts.Inquiry        `json:"pending,omitempty"`
	Frozen     *Frozen                    `json:"frozen,omitempty"`
	Receipt    json.RawMessage            `json:"receipt,omitempty"`
}

func diagnostic(code string) error { return &contracts.DiagnosticEvent{Code: code} }

func (s State) ID() string   { return fmt.Sprintf("d%d", s.Sequence) }
func (s State) Locked() bool { return s.Phase == Submitting || s.Phase == Unknown }

// Call only while holding the store lock. A live submitter never releases it
// before persisting its result, so a leftover submitting record is ambiguous.
func (s *State) Resume(key string) error {
	if s.Schema != 1 || s.Key != key || len(s.UID) != 32 || s.Sequence == 0 {
		return diagnostic("INVALID_WORKSPACE")
	}
	switch s.Phase {
	case "", Editing, Reviewed, Awaiting, Stale:
		if s.Frozen != nil {
			return diagnostic("INVALID_WORKSPACE")
		}
	case Submitting, Unknown, Committed:
		if s.Frozen == nil || s.Frozen.ID != s.requestID(s.Frozen.Payload) || (s.Phase == Committed && len(s.Receipt) == 0) {
			return diagnostic("INVALID_WORKSPACE")
		}
		if s.Phase == Submitting {
			s.Phase = Unknown
		}
	default:
		return diagnostic("INVALID_WORKSPACE")
	}
	return nil
}

func (s *State) New(key, version string, projection, content json.RawMessage) error {
	if s.Phase != "" && s.Phase != Committed {
		return diagnostic("ACTIVE_DRAFT")
	}
	if s.UID == "" {
		var uid [16]byte
		if _, err := rand.Read(uid[:]); err != nil {
			return err
		}
		s.UID = hex.EncodeToString(uid[:])
	}
	// Never reuse a revision in this workspace, even across discard/new.
	*s = State{Schema: 1, Key: key, UID: s.UID, Sequence: s.Sequence + 1, Revision: s.Revision + 1,
		Phase: Editing, Base: version, Projection: projection, Content: content}
	return nil
}

func (s *State) Discard() error {
	if s.Locked() {
		return diagnostic("SUBMIT_UNKNOWN")
	}
	*s = State{Schema: 1, Key: s.Key, UID: s.UID, Sequence: s.Sequence, Revision: s.Revision}
	return nil
}

func (s *State) editable() error {
	if s.Locked() {
		return diagnostic("SUBMIT_UNKNOWN")
	}
	if s.Phase == Stale {
		return diagnostic("STALE_BASE")
	}
	if s.Phase != Editing && s.Phase != Awaiting && s.Phase != Reviewed {
		return diagnostic("NOT_EDITABLE")
	}
	return nil
}

func (s *State) Edit(content json.RawMessage, actions []contracts.CompiledAction) error {
	if err := s.editable(); err != nil {
		return err
	}
	s.Content, s.Actions = content, actions
	s.Revision++
	s.Envelope, s.Pending, s.Phase = nil, nil, Editing
	return nil
}

func (s State) CanPreview() error {
	if err := s.editable(); err != nil {
		return err
	}
	if s.Phase == Awaiting {
		return diagnostic("PENDING_INQUIRY")
	}
	for _, a := range s.Actions {
		if a.Status != contracts.Valid {
			return diagnostic("INVALIDATED_ACTION")
		}
	}
	return nil
}

func (s *State) Review(envelope contracts.OpaqueEnvelope, pending []contracts.Inquiry) error {
	if err := s.CanPreview(); err != nil {
		return err
	}
	s.Envelope, s.Pending, s.Phase = envelope, pending, Reviewed
	if len(pending) > 0 {
		s.Phase = Awaiting
	}
	return nil
}

func (s *State) Reply(id, answer string) error {
	if s.Phase != Awaiting {
		return diagnostic("NO_INQUIRY")
	}
	for i, q := range s.Pending {
		if q.ID != id {
			continue
		}
		if q.Answer != "" || !slices.Contains(q.Options, answer) {
			return diagnostic("INVALID_REPLY")
		}
		s.Pending[i].Answer = answer
		s.Revision++
		if !slices.ContainsFunc(s.Pending, func(q contracts.Inquiry) bool { return q.Answer == "" }) {
			s.Phase = Editing
		}
		return nil
	}
	return diagnostic("NO_INQUIRY")
}

func (s State) requestID(payload json.RawMessage) string {
	// JSON marshaling normalizes whitespace and HTML escapes across saves.
	b, _ := json.Marshal([]any{s.Key, s.UID, s.Sequence, s.Revision, s.Base, payload})
	return fmt.Sprintf("draft-%x", sha256.Sum256(b))
}

func (s *State) Freeze(revision uint64, payload json.RawMessage) error {
	if revision != s.Revision {
		return diagnostic("REVISION_MISMATCH")
	}
	if err := s.CanPreview(); err != nil {
		return err
	}
	if s.Phase != Reviewed {
		return diagnostic("PREVIEW_REQUIRED")
	}
	if !json.Valid(payload) {
		return errors.New("invalid request payload")
	}
	s.Frozen = &Frozen{ID: s.requestID(payload), At: time.Now().UTC(), Payload: slices.Clone(payload)}
	s.Phase = Submitting
	return nil
}

func (s *State) Reject(stale bool) {
	// Only for a proven non-write, never for an unsuccessful verification.
	s.Phase, s.Frozen, s.Envelope, s.Pending = Editing, nil, nil, nil
	if stale {
		s.Phase = Stale
	}
}

func (s *State) Complete(receipt json.RawMessage) error {
	if !s.Locked() || s.Frozen == nil || !json.Valid(receipt) {
		return diagnostic("INVALID_WORKSPACE")
	}
	s.Phase, s.Receipt = Committed, receipt
	s.Pending, s.Envelope = nil, nil
	return nil
}
