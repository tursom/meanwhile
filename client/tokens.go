package main

import (
	"encoding/json"
	"errors"
	"flag"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

const tokensUsage = `tokens list
  tokens create game|manage|author --label 名称 --expires-at Unix秒 --confirm
  tokens revoke 凭据ID`

func tokensRequest(args []string) (string, any, error) {
	const path = "/me/tokens"
	switch {
	case len(args) == 1 && args[0] == "list":
		return path, nil, nil
	case len(args) == 2 && args[0] == "revoke" && validName(args[1]) && !strings.HasPrefix(args[1], "-"):
		return path + "/" + url.PathEscape(args[1]), nil, nil
	case len(args) >= 2 && args[0] == "create":
		fs := flag.NewFlagSet("tokens create", flag.ContinueOnError)
		fs.SetOutput(io.Discard)
		label := fs.String("label", "", "")
		expires := fs.Int64("expires-at", 0, "")
		confirm := fs.Bool("confirm", false, "")
		kind := args[1]
		if fs.Parse(args[2:]) == nil && fs.NArg() == 0 && *confirm &&
			(kind == "game" || kind == "manage" || kind == "author") &&
			strings.TrimSpace(*label) != "" && *expires > time.Now().Unix() {
			return path, map[string]any{"kind": kind, "label": *label, "expires_at": *expires, "confirm": true}, nil
		}
	}
	return "", nil, errors.New("用法: " + tokensUsage)
}

func (api *apiClient) tokens(cmd, path string, body any, raw bool, out io.Writer) error {
	var reply json.RawMessage
	var data []byte
	var err error
	if cmd == "revoke" {
		data, err = api.do(http.MethodDelete, path, nil, &reply)
	} else {
		data, err = api.call(path, body, &reply)
	}
	if err != nil || len(data) == 0 {
		return err
	}
	if cmd == "create" {
		var issued struct{ Token string }
		if json.Unmarshal(reply, &issued) != nil || !validToken(issued.Token) {
			return errors.New("签发响应缺少有效的 token，请先核对 tokens list")
		}
	}
	return api.outputJSON(out, raw, data)
}
