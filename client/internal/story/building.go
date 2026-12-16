package story

import (
	"encoding/hex"
	"encoding/json"
	"fmt"

	"story/internal/contracts"
)

type sourceReply struct {
	Action string `json:"action_id"`
	Match  bool   `json:"source_matches"`
}

type buildingTask struct {
	ID         string `json:"task_id"`
	Kind       string `json:"kind"`
	Projection struct {
		Action string `json:"action_id"`
		Scene  string `json:"scene"`
		Key    string `json:"key"`
		Text   string `json:"text"`
		Item   string `json:"item"`
	} `json:"projection"`
	Reply sourceReply `json:"reply"`
}

type envelope struct {
	Protocol string                 `json:"protocol"`
	Draft    json.RawMessage        `json:"draft"`
	Replies  map[string]sourceReply `json:"replies,omitempty"`
	Ticket   string                 `json:"ticket,omitempty"`
}

type buildingState struct {
	Replies map[string]sourceReply  `json:"replies"`
	Tasks   map[string]buildingTask `json:"tasks,omitempty"`
	Ticket  string                  `json:"ticket,omitempty"`
}

func badBuilding() error { return &contracts.DiagnosticEvent{Code: "INVALID_BUILDING"} }

func answers(raw contracts.OpaqueEnvelope, pending []contracts.Inquiry) (buildingState, error) {
	state := buildingState{Replies: make(map[string]sourceReply)}
	if len(raw) != 0 && json.Unmarshal(raw, &state) != nil {
		return state, badBuilding()
	}
	if state.Replies == nil || len(state.Tasks) != len(pending) {
		return state, badBuilding()
	}
	for _, q := range pending {
		t, ok := state.Tasks[q.ID]
		if !ok || q.Answer != "match" || t.ID == "" || !t.Reply.Match {
			return state, badBuilding()
		}
		state.Replies[t.ID] = t.Reply
	}
	state.Tasks = nil
	return state, nil
}

// BuildingPayload wraps only at the wire boundary. An initial rehearsal uses
// a plain Turn; the ticket is only included in the frozen submission.
func BuildingPayload(draft json.RawMessage, raw contracts.OpaqueEnvelope, pending []contracts.Inquiry, submit bool) (json.RawMessage, error) {
	if len(raw) == 0 && len(pending) == 0 {
		return draft, nil
	}
	state, err := answers(raw, pending)
	if err != nil {
		return nil, err
	}
	if !submit {
		state.Ticket = ""
	}
	if submit && (len(pending) != 0 || state.Ticket == "") {
		return nil, badBuilding()
	}
	return json.Marshal(envelope{Protocol: "building/1", Draft: draft, Replies: state.Replies, Ticket: state.Ticket})
}

// Read the authorized projection, not the question text or a model-provided
// task id. Short local aliases are scoped to this exact rehearsal.
func BuildingReview(report json.RawMessage, raw contracts.OpaqueEnvelope, pending []contracts.Inquiry) (contracts.OpaqueEnvelope, []contracts.Inquiry, error) {
	var b struct {
		Protocol, Path, Ticket string
		Requests               []buildingTask
	}
	if len(report) == 0 && len(raw) == 0 {
		return nil, nil, nil
	}
	if json.Unmarshal(report, &b) != nil || b.Protocol != "building/1" || b.Requests == nil || len(b.Requests) > 32 {
		return nil, nil, badBuilding()
	}
	state, err := answers(raw, pending)
	if err != nil {
		return nil, nil, err
	}
	var questions []contracts.Inquiry
	if len(b.Requests) > 0 {
		if b.Path != "review" || b.Ticket != "" {
			return nil, nil, badBuilding()
		}
		state.Ticket = ""
		state.Tasks = make(map[string]buildingTask)
		seen := make(map[string]bool)
		for i, t := range b.Requests {
			p := t.Projection
			if t.ID == "" || seen[t.ID] || state.Replies[t.ID].Match || t.Kind != "source_match" || p.Key == "" || p.Scene == "" || p.Text == "" || p.Item == "" || p.Action == "" || t.Reply.Action != p.Action || !t.Reply.Match {
				return nil, nil, badBuilding()
			}
			seen[t.ID] = true
			id := fmt.Sprintf("source_%d", i+1)
			state.Tasks[id] = t
			prompt := fmt.Sprintf("%s/%s：%s → %s", p.Scene, p.Key, p.Text, p.Item)
			questions = append(questions, contracts.Inquiry{ID: id, Prompt: prompt, Options: []string{"match"}})
		}
	} else if b.Path == "direct" && b.Ticket == "" && len(state.Replies) == 0 {
		return nil, nil, nil
	} else {
		data, err := hex.DecodeString(b.Ticket)
		if err != nil || len(data) != 32 || hex.EncodeToString(data) != b.Ticket || (b.Path != "preview" && b.Path != "review") {
			return nil, nil, badBuilding()
		}
		state.Ticket = b.Ticket
	}
	saved, err := json.Marshal(state)
	return saved, questions, err
}
