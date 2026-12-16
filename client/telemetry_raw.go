package main

import (
	"encoding/json"
	"fmt"
	"io"
	"net/http"

	"story/internal/telemetry"
)

// Only registered aliases may cross the telemetry boundary. In particular
// raw ids and unknown type strings can contain arbitrary user input.
func rawOperations(payload json.RawMessage) []string {
	var turn struct {
		Protocol string          `json:"protocol"`
		Draft    json.RawMessage `json:"draft"`
		Actions  []struct {
			Type string `json:"type"`
		} `json:"actions"`
	}
	if json.Unmarshal(payload, &turn) != nil {
		return []string{"unsupported_path"}
	}
	if turn.Protocol == "building/1" {
		inner := turn.Draft
		turn.Actions = nil
		if json.Unmarshal(inner, &turn) != nil {
			return []string{"unsupported_path"}
		}
	}
	ops := make([]string, len(turn.Actions))
	for i, a := range turn.Actions {
		switch a.Type {
		case "inventory.Give":
			ops[i] = "give"
		case "building.Prepare":
			ops[i] = "prepare"
		default:
			ops[i] = "unsupported_path"
		}
	}
	return ops
}

func (opt options) traceRaw(event string, operations []string, data map[string]any) {
	data["path"], data["operations"] = "raw", operations
	opt.trace.Emit(event, telemetry.Draft{}, data)
}

// The legacy unguided endpoint returns the JSON report in text. It need
// not include valid for a full (non-brief) successful graph preview.
func (opt options) traceRawPreview(q map[string]any, args []string, r guideResponse, data []byte) {
	report := r.Data
	var g guidePlan
	if opt.guide {
		req := guideOperation("/query", q, args)
		if decodeNumbers(r.Guide, &g) != nil || !g.valid(opt, req, r, data) {
			return
		}
	} else if len(report) == 0 && r.Text != nil {
		report = []byte(*r.Text)
	}
	var p struct {
		Version  string
		Valid    *bool
		Outcomes []json.RawMessage
		Building *struct {
			Protocol string
			Requests []json.RawMessage
		}
	}
	if json.Unmarshal(report, &p) != nil || !validHex(p.Version, 16) || (p.Valid == nil && p.Outcomes == nil) {
		return
	}
	status := "reviewed"
	if p.Valid != nil && !*p.Valid || opt.guide && g.Next.Op != "commit" {
		status = "blocked"
		if p.Building != nil && p.Building.Protocol == "building/1" && len(p.Building.Requests) > 0 {
			status = "awaiting_reply"
		}
	}
	opt.traceRaw("preview.completed", rawOperations(q["draft"].(json.RawMessage)), map[string]any{"status": status, "action_ids": []string{}})
}

// Use the same response type, guide negotiation and presentation as call
// and guidedRequest. exchangeInfo is needed for non-write proof and replays.
func (opt options) tracedExchange(api *apiClient, path string, body any, args []string, out io.Writer) ([]byte, result, error) {
	turn, submitting := body.(commitRequest)
	var operations []string
	var fields map[string]any
	if submitting {
		operations = rawOperations(turn.Turn)
		fields = map[string]any{"request_ref": opt.trace.RequestRef(turn.RequestID)}
		opt.traceRaw("submit.started", operations, fields)
	}
	info := exchangeInfo{negotiate: opt.guide && !submitting}
	var r guideResponse
	var dst any = &r.result
	if opt.guide {
		dst = &r
	}
	data, err := api.exchange(http.MethodPost, path, body, dst, &info)
	if submitting {
		target := opt
		if turn.Regenerate != "" {
			target.branch = turn.Regenerate
		}
		status := "unknown"
		_, hasView := r.Rendered.(string)
		if err != nil && (!info.sent || info.Written != nil && !*info.Written) {
			status = "rejected"
		} else if err == nil && target.matches(r.result) && hasView {
			status, fields["replayed"] = "confirmed", info.replayed
		}
		opt.traceRaw("submit."+status, operations, fields)
		if opt.guide && info.sent {
			if err != nil {
				err = &submittedError{opt.writeRecovery(info, body, err, args...)}
			} else {
				err = opt.guideReceipt(api, out, r.result, body, info)
			}
		}
	} else {
		if err == nil {
			if !opt.guide {
				var envelope struct{ Data json.RawMessage }
				if json.Unmarshal(data, &envelope) == nil {
					r.Data = envelope.Data
				}
			}
			opt.traceRawPreview(body.(map[string]any), args, r, data)
		}
		if opt.guide {
			req := guideOperation("/query", body, args)
			if err != nil {
				if req.stage == "preview" || req.stage == "director" {
					err = fmt.Errorf("%s\n%s", localInvalid, info.diagnostic(err))
				} else {
					err = fmt.Errorf("【只读失败】核对原服务、身份和目标，不要切换入口。%s", info.diagnostic(err))
				}
			} else {
				var text string
				text, err = opt.guideRead(req, r, data)
				if err == nil {
					err = api.output(out, false, nil, text)
				}
			}
		}
	}
	return data, r.result, err
}
