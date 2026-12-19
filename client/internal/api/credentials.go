package api

import (
	"bytes"
	"encoding/json"
	"errors"
	"os"
	"strings"
)

var Env = map[string]string{"game": "MW_TOKEN", "manage": "MW_MANAGE_TOKEN", "author": "MW_AUTHOR_TOKEN", "collab": "MW_COLLAB_TOKEN"}

type Credentials struct {
	Tokens       map[string]string
	env, latched map[string]bool
}

func FromEnv() (*Credentials, error) {
	c := &Credentials{map[string]string{}, map[string]bool{}, map[string]bool{}}
	for _, entry := range os.Environ() {
		k, v, _ := strings.Cut(entry, "=")
		k = strings.ToUpper(k)
		if strings.HasPrefix(k, "MW_") && strings.HasSuffix(k, "_TOKEN") && v != "" {
			c.env[v] = true
		}
	}
	seen := map[string]bool{}
	for purpose, name := range Env {
		v := os.Getenv(name)
		if v == "" {
			continue
		}
		if seen[v] || strings.ContainsAny(v, " \t\r\n") {
			return c, errors.New("不同用途的令牌必须互异且不含空白")
		}
		seen[v] = true
		c.Tokens[purpose] = v
	}
	return c, nil
}

func sensitive(key string) bool {
	return key == "approval" || key == "selection" || key == "delete_token"
}

// Latch before projecting any output, including errors and old session state.
func (c *Credentials) Latch(v any) {
	switch x := v.(type) {
	case map[string]any:
		for k, val := range x {
			if s, ok := val.(string); sensitive(k) && ok && s != "" {
				c.latched[s] = true
			}
			c.Latch(val)
		}
	case []any:
		for _, val := range x {
			c.Latch(val)
		}
	}
}

// Public returns an independent JSON tree, never altering a saved proof.
func Public(v any) any {
	switch x := v.(type) {
	case map[string]any:
		out := map[string]any{}
		for k, val := range x {
			if !sensitive(k) {
				out[k] = Public(val)
			}
		}
		return out
	case []any:
		out := make([]any, len(x))
		for i, val := range x {
			out[i] = Public(val)
		}
		return out
	}
	return v
}

func contains(s string, values map[string]bool) bool {
	for v := range values {
		if strings.Contains(s, v) {
			return true
		}
		encoded, _ := json.Marshal(v)
		if strings.Contains(s, string(encoded[1:len(encoded)-1])) {
			return true
		}
	}
	return false
}

func (c *Credentials) Contains(s string) bool { return contains(s, c.env) || contains(s, c.latched) }

func (c *Credentials) RedactSecrets(data []byte) error {
	if c.Contains(string(data)) {
		return errors.New("检测到残余凭据，已阻断输出")
	}
	return nil
}

func (c *Credentials) UnsafeRequest(body map[string]any, data []byte) bool {
	if contains(string(data), c.env) || bytes.Contains(bytes.ToLower(data), []byte(`"token":`)) {
		return true
	}
	public, _ := json.Marshal(Public(body))
	return contains(string(public), c.latched)
}

// Session files may store proofs, but never bearer credentials.
func (c *Credentials) CheckSession(data []byte) error {
	if contains(string(data), c.env) {
		return errors.New("拒绝将令牌写入会话")
	}
	return nil
}
