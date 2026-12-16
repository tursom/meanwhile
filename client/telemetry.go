package main

import (
	"bytes"

	"story/internal/contracts"
	"story/internal/telemetry"
	"story/internal/workspace"
)

func draftRef(s *workspace.State) telemetry.Draft {
	return telemetry.Draft{ID: s.ID(), Revision: s.Revision}
}

func actionIDs(s *workspace.State) []string {
	ids := make([]string, len(s.Actions))
	for i, a := range s.Actions {
		ids[i] = a.ID
	}
	return ids
}

func (d *draftSession) traceEdit(op string, next *workspace.State) {
	t := d.opt.trace
	old := &d.state
	count := len(next.Actions)
	switch op {
	case "new":
		t.Emit("draft.created", draftRef(next), map[string]any{"action_count": count})
	case "discard":
		t.Emit("draft.discarded", draftRef(old), map[string]any{"action_count": len(old.Actions), "action_ids": actionIDs(old)})
	case "input", "text", "time", "patch", "reply":
		t.Emit("draft.edited", draftRef(next), map[string]any{"field": op, "action_count": count})
	case "action":
		// Compare compiled payloads, not argv or derived consumer invalidations.
		emit := func(event string, a contracts.CompiledAction) {
			t.Emit(event, draftRef(next), map[string]any{"action_count": count, "operation": a.Operation, "action_id": a.ID})
		}
		before := make(map[string]contracts.CompiledAction, len(old.Actions))
		for _, a := range old.Actions {
			before[a.ID] = a
		}
		for _, a := range next.Actions {
			if prev, ok := before[a.ID]; !ok {
				emit("action.added", a)
			} else if prev.Operation != a.Operation || !bytes.Equal(prev.Payload, a.Payload) {
				emit("action.updated", a)
			}
			delete(before, a.ID)
		}
		for _, a := range old.Actions {
			if _, ok := before[a.ID]; ok {
				emit("action.removed", a)
			}
		}
	}
}

func (d *draftSession) tracePreview(status string) {
	if t := d.opt.trace; t != nil {
		t.Emit("preview.completed", draftRef(&d.state), map[string]any{"status": status, "action_ids": actionIDs(&d.state)})
	}
}

func (d *draftSession) traceSubmit(status string, replayed bool) {
	if t := d.opt.trace; t != nil {
		data := map[string]any{"request_ref": t.RequestRef(d.state.Frozen.ID)}
		if status == "confirmed" {
			data["replayed"] = replayed
		}
		t.Emit("submit."+status, draftRef(&d.state), data)
	}
}

func (d *draftSession) traceRecovery(status string) {
	if t := d.opt.trace; t != nil {
		t.Emit("recover.completed", draftRef(&d.state), map[string]any{"request_ref": t.RequestRef(d.state.Frozen.ID), "status": status})
	}
}
