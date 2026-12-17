package main

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"

	"story/internal/gen"
	"story/internal/story"
)

// Only describe a transfer when both inventory differences corroborate it.
func (d *draftSession) changeSummary(raw json.RawMessage) string {
	c, err := d.content()
	if err != nil || c.Minutes == nil {
		return ""
	}
	var b strings.Builder
	fmt.Fprintf(&b, "【变更核对】显式动作 %d 项，拟用时 %d 分钟。\n", len(d.state.Actions), *c.Minutes)
	if len(d.state.Actions) == 0 {
		b.WriteString(localDraftcheck + "\n")
	}
	var outcomes []struct {
		Type    string
		Roles   struct{ Actor, Recipient, Item string }
		Effects []struct {
			Owner, Field  string
			Before, After json.RawMessage
		}
	}
	if json.Unmarshal(raw, &outcomes) != nil {
		return b.String()
	}
	for _, outcome := range outcomes {
		r := outcome.Roles
		item, ok := strings.CutPrefix(r.Item, "item:")
		if gen.OperationAliases[outcome.Type] != "give" || !ok || item == "" || r.Actor == r.Recipient {
			continue
		}
		var removed, received bool
		for _, change := range outcome.Effects {
			var before, after []string
			if change.Field != "inventory" || json.Unmarshal(change.Before, &before) != nil || json.Unmarshal(change.After, &after) != nil || before == nil || after == nil {
				continue
			}
			had, has := slices.Contains(before, item), slices.Contains(after, item)
			removed = removed || change.Owner == r.Actor && had && !has
			received = received || change.Owner == r.Recipient && !had && has
		}
		if removed && received {
			fmt.Fprintf(&b, "物品归属：%s（%s → %s）\n", story.DisplayName(d.state.Projection, "inventory", item),
				guideJSON(strings.TrimPrefix(r.Actor, "character:")), story.DisplayName(d.state.Projection, "recipients", strings.TrimPrefix(r.Recipient, "character:")))
		}
	}
	return b.String()
}
