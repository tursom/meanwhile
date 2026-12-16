package main

import (
	"errors"
	"fmt"
	"os"
	"strings"
	"time"
)

type credential struct {
	kind, env, token string
}

func validToken(token string) bool {
	return token != "" && strings.IndexFunc(token, func(r rune) bool { return r < '!' || r > '~' }) < 0
}

// An empty set is the only route to a local session. Never try another
// credential after an authentication or authorization failure.
func (opt options) credentials(cmd string, apply bool) ([]credential, error) {
	if _, set := os.LookupEnv("STORY_ADMIN_TOKEN"); set {
		return nil, errors.New("STORY_ADMIN_TOKEN 已停用，请移除并按用途配置个人令牌")
	}
	var configured []credential
	for _, c := range []credential{
		{kind: "game", env: "STORY_TOKEN"},
		{kind: "manage", env: "STORY_MANAGE_TOKEN"},
		{kind: "author", env: "STORY_AUTHOR_TOKEN"},
	} {
		token, set := os.LookupEnv(c.env)
		if !set {
			continue
		}
		c.token = token
		if !validToken(c.token) {
			return nil, fmt.Errorf("%s 为空或含非法字符", c.env)
		}
		for _, prev := range configured {
			if prev.token == c.token {
				return nil, fmt.Errorf("%s 和 %s 需要独立的个人令牌", prev.env, c.env)
			}
		}
		configured = append(configured, c)
	}
	if len(configured) == 0 {
		return nil, nil
	}
	// Keep the selected credential first. The others must still agree on /me.
	want := "STORY_TOKEN"
	switch cmd {
	case "me":
		return configured, nil
	case "tokens":
		return nil, errors.New("tokens 仅限本人会话，个人令牌不能管理令牌")
	case "workshop", "stories", "form", "casting", "new":
		want = "STORY_MANAGE_TOKEN"
	case "list":
		if configured[0].kind == "manage" {
			return configured, nil
		}
	case "author":
		if apply || configured[0].kind != "game" {
			want = "STORY_AUTHOR_TOKEN"
			if !validName(opt.save) || !validName(opt.branch) {
				return nil, errors.New("使用 STORY_AUTHOR_TOKEN 需要指定 --save 和 --branch")
			}
		}
	}
	for i, c := range configured {
		if c.env == want {
			configured[0], configured[i] = c, configured[0]
			return configured, nil
		}
	}
	if want == "STORY_MANAGE_TOKEN" && cmd != "workshop" {
		return nil, fmt.Errorf("%s 需要 %s。%s", cmd, want, localHandoff)
	}
	return nil, fmt.Errorf("%s 需要 %s", cmd, want)
}

type identity struct {
	Deployment string `json:"deployment_id"`
	User       string `json:"user_id"`
	Role       string `json:"role"`
	Credential string `json:"credential_id"`
	Kind       string `json:"credential_kind"`
	Expires    int64  `json:"expires_at"`
}

func (api *apiClient) me(kind string) (identity, []byte, error) {
	var id identity
	data, err := api.call("/me", nil, &id)
	if err != nil {
		return id, nil, err
	}
	if !validName(id.Deployment) || !validName(id.User) || !validName(id.Credential) ||
		(id.Role != "user" && id.Role != "admin") || id.Kind != kind || id.Expires <= time.Now().Unix() {
		return id, nil, fmt.Errorf("/me 身份字段无效、令牌已过期或用途不是 %s", kind)
	}
	return id, data, nil
}

func (api *apiClient) authenticate(creds []credential, showMe bool) ([]byte, error) {
	if len(creds) == 0 {
		if err := api.loginLocal(); err != nil || !showMe {
			return nil, err
		}
		_, data, err := api.me("session")
		return data, err
	}
	var selected identity
	var data []byte
	for i, c := range creds {
		api.token = c.token
		id, reply, err := api.me(c.kind)
		if err != nil {
			return nil, fmt.Errorf("%s: %w", c.env, err)
		}
		if i == 0 {
			selected, data = id, reply
		} else if id.Deployment != selected.Deployment || id.User != selected.User {
			return nil, errors.New("/me 返回的 deployment_id 或 user_id 不一致，不能混用个人令牌")
		}
	}
	api.token = creds[0].token
	return data, nil
}

func (api *apiClient) loginLocal() error {
	if !api.loopback {
		return errors.New("远程服务需要显式配置个人令牌")
	}
	var config struct {
		Mode  string `json:"mode"`
		Local bool   `json:"local"`
	}
	if _, err := api.call("/auth/config", nil, &config); err != nil {
		return err
	}
	if config.Mode != "single" || !config.Local {
		return errors.New("服务未开放本机登录，请按用途配置个人令牌")
	}
	var session struct {
		Token   string `json:"token"`
		Expires int64  `json:"expires_at"`
	}
	if _, err := api.call("/auth/local", map[string]bool{"cli": true}, &session); err != nil {
		return err
	}
	if !validToken(session.Token) {
		return errors.New("本机会话缺少有效的 token")
	}
	api.local, api.token = true, session.Token
	api.secrets = append(api.secrets, session.Token)
	now := time.Now().Unix()
	if session.Expires <= now || session.Expires > now+300 {
		return errors.New("本机会话 expires_at 无效，期限须在 5 分钟内")
	}
	return nil
}

func (api *apiClient) logout() {
	if api.local {
		api.http.Timeout = 3 * time.Second
		_, _ = api.call("/auth/logout", struct{}{}, &struct{}{})
	}
}

func (api *apiClient) redact(msg string) string {
	for _, secret := range api.secrets {
		msg = strings.ReplaceAll(msg, secret, "[redacted]")
	}
	return msg
}
