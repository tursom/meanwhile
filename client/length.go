package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

const lengthUsage = "length [auto|short|medium|long|字数|最少字数-最多字数]"

func lengthLabel(value string) (string, error) {
	switch value {
	case "auto":
		return "自动", nil
	case "short", "短":
		return "短篇 200-400 字", nil
	case "medium", "中":
		return "中篇 500-800 字", nil
	case "long", "长":
		return "长篇 1000-1500 字", nil
	}
	first, last, span := strings.Cut(value, "-")
	low, err := strconv.ParseUint(first, 10, 32)
	if err != nil || low == 0 {
		return "", errors.New(lengthUsage)
	}
	if !span {
		return fmt.Sprintf("约 %d 字", low), nil
	}
	high, err := strconv.ParseUint(last, 10, 32)
	if err != nil || high < low {
		return "", errors.New(lengthUsage)
	}
	return fmt.Sprintf("%d-%d 字", low, high), nil
}

func narrationLength(args []string) (string, error) {
	root, err := os.UserConfigDir()
	if err != nil {
		if len(args) == 0 {
			return lengthLabel("auto")
		}
		return "", err
	}
	dir := filepath.Join(root, "meanwhile")
	path := filepath.Join(dir, "length")
	switch len(args) {
	case 0:
		data, err := os.ReadFile(path)
		if errors.Is(err, os.ErrNotExist) {
			return lengthLabel("auto")
		}
		if err != nil {
			return "", err
		}
		return lengthLabel(strings.TrimSpace(string(data)))
	case 1:
		label, err := lengthLabel(args[0])
		if err != nil {
			return "", err
		}
		if err := os.MkdirAll(dir, 0700); err != nil {
			return "", err
		}
		return label, os.WriteFile(path, []byte(args[0]+"\n"), 0600)
	default:
		return "", errors.New(lengthUsage)
	}
}

func showLength(args []string, out io.Writer) error {
	label, err := narrationLength(args)
	if err != nil {
		return err
	}
	_, err = fmt.Fprintln(out, "正文篇幅："+label)
	return err
}
