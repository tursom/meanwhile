package main

import (
	"encoding/json"
	"fmt"
	"io"
	"os"
	"regexp"
	"runtime"
	"strings"
	"unicode"
	"unicode/utf8"
)

//go:generate python3 -B ../tools/generate_client_guidance.py

var guideKey = regexp.MustCompile(`^[a-z][a-z0-9_.-]{0,63}$`)
var plainArg = regexp.MustCompile(`^[a-zA-Z0-9_./:@=+\p{Han}-]+$`)

// Keep one physical line per data record, including terminal and bidi controls.
func guideJSON(v any) string {
	b, _ := json.Marshal(v)
	var safe strings.Builder
	for _, r := range string(b) {
		if r <= 0xffff && (unicode.IsControl(r) || unicode.Is(unicode.Cf, r)) {
			fmt.Fprintf(&safe, `\u%04x`, r)
		} else {
			safe.WriteRune(r)
		}
	}
	return safe.String()
}

// Render argv, never a server-provided command. Do not guess a shell on Windows.
func (opt options) guideCommand(args ...string) string {
	argv := []string{"client/story", "--guide"}
	if opt.explicitURL {
		argv = append(argv, "--url", opt.base)
	}
	if opt.save != "" && opt.branch != "" {
		argv = append(argv, "--save", opt.save, "--branch", opt.branch)
	}
	argv = append(argv, args...)
	for _, arg := range argv {
		if runtime.GOOS == "windows" || !utf8.ValidString(arg) || strings.IndexFunc(arg, func(r rune) bool {
			return !unicode.IsPrint(r)
		}) >= 0 {
			return "argv: " + guideJSON(argv)
		}
	}
	for i, arg := range argv {
		if !plainArg.MatchString(arg) {
			argv[i] = "'" + strings.ReplaceAll(arg, "'", `'"'"'`) + "'"
		}
	}
	return strings.Join(argv, " ")
}

func (opt options) startGuide(out io.Writer) error {
	if opt.explicitURL {
		if _, err := newAPI(opt.base); err != nil {
			return err
		}
	}
	_, err := fmt.Fprintln(out, localStart+"\n"+opt.guideCommand("list"))
	return err
}

func (opt options) guideList(list saveList, creds []credential) string {
	game, manage := len(creds) == 0, len(creds) == 0
	for _, c := range creds {
		game = game || c.kind == "game"
		manage = manage || c.kind == "manage"
	}
	var b strings.Builder
	if len(list.Saves) == 0 {
		if !manage {
			return localEmpty
		}
		fmt.Fprintln(&b, "还没有存档。")
	} else {
		fmt.Fprintln(&b, "【存档 · 只读】")
		for _, s := range list.Saves {
			fmt.Fprintf(&b, "档 %s / %s #%d 步 %d 故事=%s 时间=%s", guideJSON(s.Name), guideJSON(s.Branch), s.Head, s.Step, guideJSON(s.Story), guideJSON(s.Time))
			if s.Archived {
				b.WriteString(" [已归档]")
			}
			if s.Error != "" {
				fmt.Fprintf(&b, " 错误=%s", guideJSON(s.Error))
			}
			b.WriteByte('\n')
		}
	}
	fmt.Fprintf(&b, "当前档：%s\n", guideJSON(list.Active))
	envSave, envBranch := os.Getenv("STORY_SAVE"), os.Getenv("STORY_BRANCH")
	if envSave != opt.save || envBranch != opt.branch {
		fmt.Fprintf(&b, "环境：%s / %s\n", guideJSON(envSave), guideJSON(envBranch))
	}
	if opt.save != "" || opt.branch != "" {
		fmt.Fprintf(&b, "本次指定：%s / %s（不切换当前档）\n", guideJSON(opt.save), guideJSON(opt.branch))
	}
	if !game {
		fmt.Fprintln(&b, localManage)
	}
	if !game || len(list.Saves) == 0 {
		opt.save, opt.branch = "", ""
		fmt.Fprintln(&b, localStories+"\n"+opt.guideCommand("stories"))
		return b.String()
	}
	current, err := list.current()
	if opt.save == "" && err == nil {
		opt.save = current.Name
		if opt.branch == "" {
			opt.branch = current.Branch
		}
	} else if opt.branch == "" {
		opt.branch = "main"
	}
	for _, s := range list.Saves {
		if s.Name == opt.save && s.Error == "" && validName(opt.branch) {
			if s.Branch != opt.branch {
				fmt.Fprintln(&b, "指定分支不同于档内活动分支，尚未核实。请先确认玩家指定的目标。")
			}
			fmt.Fprintln(&b, localContinue+"\n"+opt.guideCommand("context"))
			return b.String()
		}
	}
	fmt.Fprintln(&b, localChoose)
	return b.String()
}
