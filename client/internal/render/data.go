package render

import (
	"encoding/binary"
	"fmt"
	"math/big"
	"sort"
	"strconv"
	"strings"
)

type object = map[string]any

func obj(v any) object  { m, _ := v.(object); return m }
func list(v any) []any  { a, _ := v.([]any); return a }
func text(v any) string { s, _ := v.(string); return s }

func first(m object, names ...string) string {
	for _, name := range names {
		if s := text(m[name]); s != "" {
			return s
		}
	}
	return ""
}

func keys(m object) []string {
	ks := make([]string, 0, len(m))
	for k := range m {
		ks = append(ks, k)
	}
	sort.Strings(ks)
	return ks
}

func joined(values []any, sep string) string {
	parts := make([]string, len(values))
	for i, v := range values {
		parts[i] = Data(v)
	}
	return strings.Join(parts, sep)
}

func tag(m object) string {
	_, hasPayload := m["v"]
	if (hasPayload && len(m) == 2) || (len(m) == 1 && m["t"] == "null") {
		return text(m["t"])
	}
	return ""
}

// Data renders ordinary JSON and protocol Values, preserving exact JSON numbers.
func Data(v any) string {
	switch x := v.(type) {
	case nil:
		return "null"
	case string:
		return Sanitize(x)
	case []any:
		return "[" + joined(x, ", ") + "]"
	case object:
		payload := x["v"]
		switch tag(x) {
		case "null":
			return "null"
		case "bool", "int", "float", "str", "list", "ref":
			return Data(payload)
		case "map":
			return dataMap(obj(payload), nil)
		case "decimal":
			m := obj(payload)
			coeff, ok := bigint(m["coeff"])
			if scale, err := strconv.ParseInt(fmt.Sprint(m["scale"]), 10, 32); ok && err == nil {
				return decimal(coeff, int(scale))
			}
		case "rational":
			if pair := list(payload); len(pair) == 2 {
				n, nok := bigint(pair[0])
				d, dok := bigint(pair[1])
				if nok && dok {
					return n + "/" + d
				}
			}
		}
		if id := obj(x["id"]); len(x) == 3 && id["id"] != nil {
			switch x["origin"] {
			case "persistent":
				return Data(x["scope"]) + ":" + Data(id["id"])
			case "ephemeral":
				return "overlay#" + Data(x["overlay"]) + ":" + Data(id["id"])
			}
		}
		return dataMap(x, nil)
	default:
		return Sanitize(fmt.Sprint(x))
	}
}

func fieldName(fields object, key string) string {
	if label := text(fields[key]); label != "" {
		return Sanitize(label)
	}
	return Sanitize(key)
}

func dataMap(m, fields object) string {
	parts := make([]string, 0, len(m))
	for _, k := range keys(m) {
		parts = append(parts, fieldName(fields, k)+": "+Data(m[k]))
	}
	return "{" + strings.Join(parts, ", ") + "}"
}

// num-bigint wire format: [sign, little-endian u32 limbs].
func bigint(v any) (string, bool) {
	pair := list(v)
	if len(pair) != 2 || list(pair[1]) == nil {
		return "", false
	}
	limbs := list(pair[1])
	buf := make([]byte, 4*len(limbs))
	for i, limb := range limbs {
		n, err := strconv.ParseUint(fmt.Sprint(limb), 10, 32)
		if err != nil {
			return "", false
		}
		binary.BigEndian.PutUint32(buf[len(buf)-4*(i+1):], uint32(n))
	}
	n := new(big.Int).SetBytes(buf)
	switch fmt.Sprint(pair[0]) {
	case "-1":
		n.Neg(n)
	case "0":
		return "0", true
	case "1":
	default:
		return "", false
	}
	return n.String(), true
}

// Decimal is coeff * 10^scale. Do not expand an arbitrary i32 exponent.
func decimal(coeff string, scale int) string {
	if scale < -40 || scale > 40 {
		return coeff + "e" + strconv.Itoa(scale)
	}
	if scale >= 0 {
		return coeff + strings.Repeat("0", scale)
	}
	digits := strings.TrimPrefix(coeff, "-")
	sign := coeff[:len(coeff)-len(digits)]
	if point := len(digits) + scale; point > 0 {
		return sign + digits[:point] + "." + digits[point:]
	}
	return sign + "0." + strings.Repeat("0", -scale-len(digits)) + digits
}
