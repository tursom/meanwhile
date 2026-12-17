package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"story/internal/gen"
)

type apiClient struct {
	base, root, token string
	http              http.Client
	loopback, local   bool
	secrets           []string
}

func newAPI(base string) (*apiClient, error) {
	u, err := url.Parse(base)
	if err != nil || (u.Scheme != "https" && u.Scheme != "http") || u.Hostname() == "" ||
		u.User != nil || strings.ContainsAny(base, "?#") || strings.HasSuffix(u.Host, ":") {
		return nil, errors.New("服务地址须为 HTTP(S) 基址，不得包含凭据、查询或片段")
	}
	if port := u.Port(); port != "" {
		if n, err := strconv.ParseUint(port, 10, 16); err != nil || n == 0 {
			return nil, errors.New("服务端口无效")
		}
	}
	// Direct, fresh connections: no environment proxy or replay on a stale connection.
	transport := &http.Transport{DisableKeepAlives: true, DialContext: (&net.Dialer{}).DialContext}
	ip, _ := netip.ParseAddr(u.Hostname())
	localhost := strings.EqualFold(u.Hostname(), "localhost")
	loopback := localhost || (ip.IsLoopback() && ip.Zone() == "")
	if localhost {
		// Never trust DNS or a hosts entry to keep local login on this machine.
		transport.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
			_, port, err := net.SplitHostPort(addr)
			if err != nil {
				return nil, err
			}
			return (&net.Dialer{}).DialContext(ctx, network, net.JoinHostPort("127.0.0.1", port))
		}
	} else if u.Scheme == "http" && !loopback {
		return nil, errors.New("远程服务必须使用 HTTPS；HTTP 仅限回环地址或 localhost")
	}
	return &apiClient{
		base: strings.TrimRight(u.String(), "/"),
		root: strings.TrimRight(u.String(), "/") + "/api/v1", loopback: loopback,
		http: http.Client{
			Transport: transport, Timeout: 60 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		},
	}, nil
}

func readLimited(r io.Reader, limit int64) ([]byte, error) {
	b, err := io.ReadAll(io.LimitReader(r, limit+1))
	if int64(len(b)) > limit {
		return nil, fmt.Errorf("数据超过 %d 字节", limit)
	}
	return b, err
}

func (api *apiClient) call(path string, body, result any) ([]byte, error) {
	method := http.MethodGet
	if body != nil {
		method = http.MethodPost
	}
	return api.do(method, path, body, result)
}

var errConfirmationRequired = errors.New("HTTP 403 confirmation_required")

func (api *apiClient) do(method, path string, body, result any) ([]byte, error) {
	return api.exchange(method, path, body, result, nil)
}

// Per request, never shared with authentication, confirmation, or logout.
type exchangeInfo struct {
	negotiate, sent, replayed bool
	Code                      string          `json:"code"`
	Written                   *bool           `json:"written"`
	Path                      json.RawMessage `json:"path"`
}

func (api *apiClient) exchange(method, path string, body, result any, info *exchangeInfo) ([]byte, error) {
	var reader io.Reader
	if body != nil {
		payload, err := json.Marshal(body)
		if err != nil {
			return nil, errors.New("请求 JSON 编码失败")
		}
		reader = bytes.NewReader(payload)
	}
	req, err := http.NewRequest(method, api.root+path, reader)
	if err != nil {
		return nil, errors.New("请求地址无效")
	}
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	if api.token != "" {
		req.Header.Set("Authorization", "Bearer "+api.token)
	}
	if info != nil {
		if info.negotiate {
			req.Header.Set("Story-Guide", "1")
		}
		info.sent = true
	}
	resp, err := api.http.Do(req)
	if err != nil {
		if errors.Is(err, context.DeadlineExceeded) {
			return nil, errors.New("HTTP 请求超时")
		}
		// net/http errors can contain the full URL (including context keywords).
		return nil, errors.New("HTTP 请求失败，请检查服务地址、网络和 TLS 证书")
	}
	defer resp.Body.Close()
	if info != nil {
		info.replayed = strings.EqualFold(resp.Header.Get("Idempotency-Replayed"), "true")
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		msg := fmt.Sprintf("HTTP %d %s", resp.StatusCode, http.StatusText(resp.StatusCode))
		data, err := readLimited(resp.Body, 64<<10)
		var fields map[string]json.RawMessage
		if err == nil && json.Unmarshal(data, &fields) == nil {
			var envelope gen.ErrorEnvelope
			if json.Unmarshal(data, &envelope) == nil && envelope.Error.Code != "" {
				e := envelope.Error
				code := e.Code
				if !gen.KnownError(code) {
					code = "UNKNOWN"
				}
				msg += " " + code + ": " + strconv.Quote(api.redact(e.Detail))
				if e.Written != nil {
					msg += fmt.Sprintf(" (written=%t)", *e.Written)
				}
				if s := e.Span; s != nil {
					msg += fmt.Sprintf(" [%q %q %d:%d]", api.redact(s.PackID), api.redact(s.Rule), s.Line, s.Col)
				}
				return nil, errors.New(msg)
			}
			if info != nil && utf8.Valid(data) {
				var failure exchangeInfo
				if json.Unmarshal(data, &failure) == nil {
					info.Code, info.Written, info.Path = failure.Code, failure.Written, failure.Path
				}
			}
			if resp.StatusCode == http.StatusForbidden && confirmationRequired(fields) {
				return nil, errConfirmationRequired
			}
			for _, key := range []string{"detail", "message", "error"} {
				var reason string
				if json.Unmarshal(fields[key], &reason) == nil && reason != "" {
					msg += ": " + strconv.Quote(api.redact(reason))
					break
				}
			}
		}
		return nil, errors.New(msg)
	}
	if resp.StatusCode == http.StatusNoContent && method == http.MethodDelete {
		return nil, nil
	}
	data, err := readLimited(resp.Body, 64<<20)
	if err != nil {
		return nil, fmt.Errorf("读取 HTTP 响应失败: %w", err)
	}
	if !utf8.Valid(data) || json.Unmarshal(data, result) != nil {
		return nil, errors.New("API 未返回有效的 UTF-8 JSON 或字段类型不符")
	}
	return data, nil
}

type save struct {
	Name, Error string
	Branch      string `json:"active_branch"`
	Active      *bool  `json:"active"`
	Story       string `json:"story_id"`
	Head        int64  `json:"head_node"`
	Step        int64  `json:"step"`
	Time        string `json:"time_label"`
	Archived    bool   `json:"archived"`
}

type saveList struct {
	Active string `json:"active_slot"`
	Saves  []save `json:"saves"`
}

func (api *apiClient) list() (saveList, []byte, error) {
	var list saveList
	data, err := api.call("/saves", nil, &list)
	if err != nil {
		return list, nil, err
	}
	if list.Saves == nil {
		return list, nil, errors.New("存档列表缺少 saves 数组")
	}
	seen := make(map[string]bool)
	for _, s := range list.Saves {
		if !validName(s.Name) || seen[s.Name] || (s.Active != nil && *s.Active != (s.Name == list.Active)) {
			return list, nil, errors.New("存档列表的档名或当前档标记不一致")
		}
		seen[s.Name] = true
	}
	return list, data, nil
}

func (list saveList) current() (save, error) {
	for _, s := range list.Saves {
		if s.Name == list.Active {
			if s.Error != "" || !validName(s.Branch) {
				return save{}, errors.New("当前档不可用或缺少有效的 active_branch")
			}
			return s, nil
		}
	}
	return save{}, errors.New("没有有效的当前档，请用 --save 指定存档")
}

func (list saveList) text() string {
	var b strings.Builder
	for _, s := range list.Saves {
		mark := " "
		if s.Name == list.Active {
			mark = "*"
		}
		fmt.Fprint(&b, mark, " ", s.Name, " ")
		if s.Error != "" {
			fmt.Fprintf(&b, "错误: %q", s.Error)
		} else {
			fmt.Fprintf(&b, "%s %s #%d 步 %d %s", s.Story, s.Branch, s.Head, s.Step, s.Time)
		}
		if s.Archived {
			b.WriteString(" [已归档]")
		}
		b.WriteByte('\n')
	}
	return b.String()
}
