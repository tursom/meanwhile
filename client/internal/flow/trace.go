package flow

import (
	"strconv"

	"mw/internal/session"
	"mw/internal/telemetry"
)

// Emit only the closed event shapes in evaluation/telemetry.py. Never include
// arguments, server text, continuations or the unblinded request ID.
func (c *cli) event(name string, d *session.Draft, status string) {
	if c.trace == nil || d == nil {
		return
	}
	ref := c.trace.RequestRef(d.ID)
	revision, _ := strconv.ParseUint(d.Revision.String(), 10, 64)
	data := obj{"request_ref": ref}
	switch name {
	case "draft.created":
		data = obj{"action_count": len(d.Steps)}
	case "draft.discarded", "preview.completed":
		ids := make([]string, len(d.Steps))
		for i := range ids {
			ids[i] = ref + ":" + strconv.Itoa(i+1)
		}
		data = obj{"action_ids": ids}
		if name == "draft.discarded" {
			data["action_count"] = len(ids)
		} else {
			data["status"] = status
		}
	case "submit.confirmed":
		data["replayed"] = d.Receipt["replayed"] == true
	case "recover.completed":
		data["status"] = status
	}
	c.trace.Emit(name, telemetry.Draft{ID: ref, Revision: max(1, revision)}, data)
}
