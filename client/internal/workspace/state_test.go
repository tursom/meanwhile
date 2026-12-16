package workspace

import (
	"encoding/json"
	"testing"

	"story/internal/contracts"
)

func TestStateFreezeRecovery(t *testing.T) {
	s := State{}
	data := json.RawMessage(`{"value":"<test>"}`)
	if err := s.New("scope", "base", data, data); err != nil {
		t.Fatal(err)
	}
	if s.New("scope", "base", data, data) == nil || s.Freeze(s.Revision, data) == nil {
		t.Fatal("unsafe draft")
	}
	if err := s.Review(data, nil); err != nil {
		t.Fatal(err)
	}
	if err := s.Freeze(s.Revision, data); err != nil {
		t.Fatal(err)
	}
	b, _ := json.Marshal(s)
	var loaded State
	if err := json.Unmarshal(b, &loaded); err != nil {
		t.Fatal(err)
	}
	if loaded.Resume("other") == nil || loaded.Resume("scope") != nil || loaded.Phase != Unknown || loaded.Frozen.ID != s.Frozen.ID {
		t.Fatal("request not restored")
	}
	if loaded.Discard() == nil || loaded.Edit(data, nil) == nil || loaded.Freeze(s.Revision, data) == nil || loaded.New("scope", "v", data, data) == nil {
		t.Fatal("write during recovery")
	}
	if err := loaded.Complete(data); err != nil {
		t.Fatal(err)
	}
	if err := loaded.New("scope", "v", data, data); err != nil || loaded.Revision <= s.Revision || loaded.ID() == s.ID() {
		t.Fatal("reused revision")
	}
	s.Frozen.Payload = json.RawMessage(`{"edited":true}`)
	if s.Resume("scope") == nil {
		t.Fatal("accepted altered request")
	}
}

func TestInquiriesAndEdits(t *testing.T) {
	var s State
	data := json.RawMessage(`{}`)
	if err := s.New("scope", "base", data, data); err != nil {
		t.Fatal(err)
	}
	q := []contracts.Inquiry{{ID: "one", Options: []string{"yes"}}, {ID: "two", Options: []string{"yes"}}}
	if err := s.Review(data, q); err != nil {
		t.Fatal(err)
	}
	if s.Reply("one", "no") == nil || s.Reply("one", "yes") != nil || s.CanPreview() == nil || s.Reply("one", "yes") == nil {
		t.Fatal("incorrect inquiry transitions")
	}
	if s.Reply("two", "yes") != nil || s.CanPreview() != nil || s.Freeze(s.Revision, data) == nil {
		t.Fatal("must rehearse again")
	}
	if err := s.Review(data, nil); err != nil {
		t.Fatal(err)
	}
	if err := s.Edit(data, []contracts.CompiledAction{{Status: contracts.Invalidated}}); err != nil {
		t.Fatal(err)
	}
	if s.Phase != Editing || s.Pending != nil || s.Envelope != nil || s.CanPreview() == nil {
		t.Fatal("stale data survived edit")
	}
}
