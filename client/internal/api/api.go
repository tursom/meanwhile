// Package api owns the v2 transport. Only generated route templates are passed by flow.
package api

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

	"mw/internal/gen"
)

type Client struct {
	Base string
	http http.Client
	*Credentials
}

func New(base string, creds *Credentials) (*Client, error) {
	u, err := url.Parse(base)
	if err != nil || u.Scheme != "https" && u.Scheme != "http" || u.Hostname() == "" || u.User != nil || strings.ContainsAny(base, "?#") || strings.HasSuffix(u.Host, ":") {
		return nil, errors.New("需要无凭据、查询和片段的 HTTP(S) 基址")
	}
	if p := u.Port(); p != "" {
		if n, e := strconv.ParseUint(p, 10, 16); e != nil || n == 0 {
			return nil, errors.New("端口无效")
		}
	}
	// No environment proxies, no automatic redirects or stale-connection retries.
	t := &http.Transport{DisableKeepAlives: true}
	ip, _ := netip.ParseAddr(u.Hostname())
	if strings.EqualFold(u.Hostname(), "localhost") {
		t.DialContext = func(ctx context.Context, network, addr string) (net.Conn, error) {
			_, port, e := net.SplitHostPort(addr)
			if e != nil {
				return nil, e
			}
			return (&net.Dialer{}).DialContext(ctx, network, net.JoinHostPort("127.0.0.1", port))
		}
	} else if u.Scheme == "http" && (!ip.IsLoopback() || ip.Zone() != "") {
		return nil, errors.New("远程服务必须使用 HTTPS")
	}
	return &Client{strings.TrimRight(u.String(), "/"), http.Client{Transport: t, Timeout: 60 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}, creds}, nil
}

type Failure struct {
	gen.ErrorEnvelope
	Status int
}

func (f *Failure) Error() string {
	e := f.ErrorEnvelope.Error
	code := e.Code
	if !gen.KnownError(code) {
		code = "UNKNOWN"
	}
	if code == "GUARD_REJECTED" {
		code += " 当前规则限制"
	}
	msg := fmt.Sprintf("HTTP %d %s: %s", f.Status, code, e.Detail)
	if hint, ok := e.Context["hint"].(string); ok {
		msg += " · " + hint
	}
	if e.Written != nil {
		msg += fmt.Sprintf(" (written=%t)", *e.Written)
	}
	return msg
}

func (c *Client) Do(purpose, method, path string, body map[string]any) (map[string]any, error) {
	token := c.Tokens[purpose]
	if token == "" {
		return nil, fmt.Errorf("需要配置 %s", Env[purpose])
	}
	var reader io.Reader
	if body != nil {
		data, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		if c.UnsafeRequest(body, data) {
			return nil, errors.New("请求中不得包含令牌")
		}
		reader = bytes.NewReader(data)
	}
	if c.Contains(path) {
		return nil, errors.New("请求地址含凭据")
	}
	req, err := http.NewRequest(method, c.Base+path, reader)
	if err != nil {
		return nil, errors.New("请求地址无效")
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := c.http.Do(req)
	if err != nil {
		return nil, errors.New("HTTP 请求失败，请检查服务地址、网络与 TLS")
	}
	defer resp.Body.Close()
	const max = 64 << 20
	data, err := io.ReadAll(io.LimitReader(resp.Body, max+1))
	if err != nil || len(data) > max || !utf8.Valid(data) {
		return nil, errors.New("HTTP 响应不完整或过大")
	}
	var raw map[string]any
	dec := json.NewDecoder(bytes.NewReader(data))
	dec.UseNumber()
	if !json.Valid(data) || dec.Decode(&raw) != nil || raw == nil {
		return nil, fmt.Errorf("HTTP %d: 无效 JSON 响应", resp.StatusCode)
	}
	c.Latch(raw)
	if resp.StatusCode/100 != 2 {
		f := &Failure{Status: resp.StatusCode}
		if json.Unmarshal(data, &f.ErrorEnvelope) != nil || f.ErrorEnvelope.Error.Code == "" {
			return nil, fmt.Errorf("HTTP %d: 无效错误信封", resp.StatusCode)
		}
		return nil, f
	}
	return raw, nil
}
