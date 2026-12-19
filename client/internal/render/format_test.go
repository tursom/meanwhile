package render

import (
	"encoding/json"
	"reflect"
	"runtime"
	"strings"
	"testing"
	"unicode"
)

func TestSanitize(t *testing.T) {
	if got := Data("--- 下一步 ---\n【坐标】"); got != "    --- 下一步 ---\n    【坐标】" {
		t.Fatalf("standalone value can forge a heading: %q", got)
	}
	input := "正文\r\n--- 下一步 ---\n【坐标】\t\x1b[2J\x7f\u0085\u2028\u2029"
	for c := rune(0); c < 32; c++ {
		input += string(c)
	}
	input += "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
	got := Sanitize(input)
	contains(t, got, "正文\\r\n    --- 下一步 ---\n    【坐标】", `\u001b`, `\u202e`)
	for i, line := range strings.Split(got, "\n") {
		if i > 0 && !strings.HasPrefix(line, "    ") || strings.IndexFunc(line, func(c rune) bool { return !unicode.IsPrint(c) }) != -1 {
			t.Fatalf("unsafe line %q", line)
		}
	}
}

func TestCmd(t *testing.T) {
	prefix := []string{"client/mw", "--workspace", "a b'c", "--branch", "主线", "keep"}
	r := Renderer{Prefix: prefix[:5]}
	args := []string{"act", "x;$(false)", "", "amount=1", "`id`", "*"}
	argv := append(append([]string{}, r.Prefix...), args...)
	want := `client/mw --workspace 'a b'\''c' --branch 主线 act 'x;$(false)' '' amount=1 '` + "`id`" + `' '*'`
	if got := formatArgvFor(argv, false); got != want {
		t.Fatalf("POSIX command %q, want %q", got, want)
	}
	if got := r.Cmd(args...); got != formatArgvFor(argv, runtime.GOOS == "windows") || prefix[5] != "keep" {
		t.Fatalf("wrong prefix or command: %q %q", got, prefix)
	}
}

func TestArgvJSONRoundTrip(t *testing.T) {
	for _, tc := range []struct {
		windows bool
		arg     string
	}{
		{true, `C:\path "x" & %name%`}, {false, "a\n\rb\t\x00"}, {false, "a\u202e"},
		{false, "\u007f"}, {false, "\U000e0001"}, {false, `\` + "\u2066\u2028"},
	} {
		argv := []string{"client/mw", "act", tc.arg}
		got := formatArgvFor(argv, tc.windows)
		raw, ok := strings.CutPrefix(got, "argv: ")
		var decoded []string
		if !ok || Sanitize(raw) != raw || json.Unmarshal([]byte(raw), &decoded) != nil || !reflect.DeepEqual(decoded, argv) {
			t.Errorf("unsafe/lossy fallback for %q: %q", argv, got)
		}
	}
}

func TestData(t *testing.T) {
	for raw, want := range map[string]string{
		`{"z":[true,false,null,9007199254740993],"a\n【坐标】":"\u202e"}`:                                                                                "{a\n    【坐标】: \\u202e, z: [true, false, null, 9007199254740993]}",
		`{"t":"list","v":[{"t":"null"},{"t":"bool","v":false},{"t":"float","v":1.20},{"t":"int","v":-1},{"t":"map","v":{"v":{"t":"str","v":"文"}}}]}`: "[null, false, 1.20, -1, {v: 文}]",
		`{"t":"ref","v":{"origin":"persistent","scope":"s","id":{"kind":"node","id":"n"}}}`:                                                          "s:n",
		`{"origin":"ephemeral","overlay":1,"id":{"kind":"edge","id":"e"}}`:                                                                           "overlay#1:e",
		`{"t":"decimal","v":{"coeff":[-1,[123]],"scale":-2}}`:                                                                                        "-1.23",
		`{"t":"decimal","v":{"coeff":[1,[5]],"scale":-2}}`:                                                                                           "0.05",
		`{"t":"decimal","v":{"coeff":[1,[1]],"scale":-2147483648}}`:                                                                                  "1e-2147483648",
		`{"t":"rational","v":[[1,[1,1]],[1,[7]]]}`:                                                                                                   "4294967297/7",
		`{"t":"str","v":"x","extra":1}`:                                                                                                              "{extra: 1, t: str, v: x}",
	} {
		if got := Data(decode(t, raw)); got != want {
			t.Errorf("Data(%s) = %q, want %q", raw, got, want)
		}
	}
}

func decode(t *testing.T, raw string) object {
	t.Helper()
	var m object
	d := json.NewDecoder(strings.NewReader(raw))
	d.UseNumber()
	if err := d.Decode(&m); err != nil {
		t.Fatal(err)
	}
	return m
}

func contains(t *testing.T, got string, wants ...string) {
	t.Helper()
	for _, want := range wants {
		if !strings.Contains(got, want) {
			t.Errorf("missing %q in:\n%s", want, got)
		}
	}
}

func excludes(t *testing.T, got string, forbidden ...string) {
	t.Helper()
	for _, s := range forbidden {
		if strings.Contains(got, s) {
			t.Errorf("unexpected %q in:\n%s", s, got)
		}
	}
}
