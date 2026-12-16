package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"os"
	"strings"
)

// Host metadata is derived from the parsed operation and the validated API
// response, never from headings in the transcript. Keep stdout atomic on error.
type hostOutput struct {
	bytes.Buffer
	Event *hostEvent
}

type hostEvent struct {
	Op       string  `json:"op"`
	Save     string  `json:"save"`
	Branch   string  `json:"branch"`
	Version  string  `json:"version"`
	Mode     string  `json:"mode,omitempty"`
	Rendered *string `json:"rendered,omitempty"`
}

func runHosted(argv []string, in io.Reader, out io.Writer) error {
	var captured hostOutput
	if err := run(argv, in, &captured); err != nil {
		return err
	}
	return json.NewEncoder(out).Encode(map[string]any{
		"format": "story-host/1", "text": captured.String(), "event": captured.Event,
	})
}

// Only a host that has the exact original message can enable this check.
// Never substitute content: a changed draft may require a new rehearsal.
func checkHostInput(turn commitRequest) error {
	want := os.Getenv("STORY_INPUT_SHA256")
	if want == "" || turn.Regenerate != "" {
		return nil
	}
	var fields map[string]json.RawMessage
	if err := json.Unmarshal(turn.Turn, &fields); err != nil {
		return errors.New(localInput)
	}
	var protocol string
	if json.Unmarshal(fields["protocol"], &protocol) == nil && protocol == "building/1" {
		draft := fields["draft"]
		fields = nil
		if err := json.Unmarshal(draft, &fields); err != nil {
			return errors.New(localInput)
		}
	}
	var input *string
	if json.Unmarshal(fields["input"], &input) != nil || input == nil {
		return errors.New(localInput)
	}
	sum := sha256.Sum256([]byte(*input))
	if hex.EncodeToString(sum[:]) != want {
		return errors.New(localInput)
	}
	return nil
}

func (opt options) hostEvent(api *apiClient, out io.Writer, op string, r result) error {
	host, ok := out.(*hostOutput)
	if !ok {
		return nil
	}
	event := &hostEvent{Op: op, Save: r.Save, Branch: r.Branch, Version: r.Version}
	switch op {
	case "context":
		if !opt.matches(r) || (r.Mode != "full" && r.Mode != "delta" && r.Mode != "turn") {
			return nil
		}
		event.Mode = r.Mode
	case "commit", "verify":
		view, ok := r.Rendered.(string)
		if !opt.matches(r) || !ok {
			return errors.New("无法核实玩家视图，停止并核对原回执，勿重交")
		}
		for _, secret := range api.secrets {
			if strings.Contains(view, secret) {
				return errors.New("玩家视图包含认证信息，已拒绝输出，勿重交")
			}
		}
		event.Rendered = &view
	default:
		return nil
	}
	host.Event = event
	return nil
}
