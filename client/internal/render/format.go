// Package render formats authorized projections for the human-readable CLI.
package render

import (
	"encoding/json"
	"fmt"
	"runtime"
	"strings"
	"unicode"
	"unicode/utf16"
	"unicode/utf8"
)

// Renderer carries the executable and the global arguments for suggested commands.
type Renderer struct {
	Prefix []string
}

// Sanitize keeps continuation lines indented. Never pass its result to a shell:
// command arguments must be quoted from the original, unmodified values.
func Sanitize(s string) string {
	var b strings.Builder
	// Standalone query values may start at column zero, without a field label.
	if strings.HasPrefix(s, "---") || strings.HasPrefix(s, "【") || strings.HasPrefix(s, "•") {
		b.WriteString("    ")
	}
	for _, c := range s {
		switch c {
		case '\n':
			b.WriteString("\n    ")
		case '\r':
			b.WriteString(`\r`)
		case '\t':
			b.WriteString(`\t`)
		default:
			writePrintable(&b, c)
		}
	}
	return b.String()
}

// JSON-compatible escapes also work inside the argv fallback. IsPrint excludes
// bidi controls, terminal controls and Unicode line/paragraph separators.
func writePrintable(b *strings.Builder, c rune) {
	if unicode.IsPrint(c) {
		b.WriteRune(c)
	} else if c <= 0xffff {
		fmt.Fprintf(b, `\u%04x`, c)
	} else {
		hi, lo := utf16.EncodeRune(c)
		fmt.Fprintf(b, `\u%04x\u%04x`, hi, lo)
	}
}

// Cmd formats an argv without mutating Prefix, even when its slice has capacity.
func (r Renderer) Cmd(args ...string) string {
	argv := make([]string, len(r.Prefix), len(r.Prefix)+len(args))
	copy(argv, r.Prefix)
	return formatArgv(append(argv, args...))
}

func formatArgv(argv []string) string {
	return formatArgvFor(argv, runtime.GOOS == "windows")
}

func formatArgvFor(argv []string, windows bool) string {
	words := make([]string, 0, len(argv))
	for _, arg := range argv {
		if windows || !utf8.ValidString(arg) || strings.IndexFunc(arg, func(c rune) bool { return !unicode.IsPrint(c) }) >= 0 {
			encoded, _ := json.Marshal(argv)
			var b strings.Builder
			b.WriteString("argv: ")
			for _, c := range string(encoded) {
				writePrintable(&b, c)
			}
			return b.String()
		}
		if arg == "" || strings.IndexFunc(arg, unsafeWord) >= 0 {
			arg = "'" + strings.ReplaceAll(arg, "'", `'\''`) + "'"
		}
		words = append(words, arg)
	}
	return strings.Join(words, " ")
}

func unsafeWord(c rune) bool {
	return !unicode.IsLetter(c) && !unicode.IsDigit(c) && !strings.ContainsRune("_@%+=:,./-", c)
}
