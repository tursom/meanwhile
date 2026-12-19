package coerce

import (
	"encoding/json"
	"fmt"
	"math"
	"math/big"
	"slices"
	"strings"
)

// A zero rule checks the wire format alone (e.g. a barrier reply).
func (r rule) check(value any) error {
	m := object(value)
	tag := text(m["t"])
	v, present := m["v"]
	base, optional := inner(r.typ, "optional")
	if tag == "null" && (optional || r.typ == "") && v == nil && (len(m) == 1 || len(m) == 2 && present) {
		return nil
	}
	item, list := inner(base, "list")
	expected := base
	switch {
	case list:
		expected = "list"
	case refType(base):
		expected = "ref"
	case len(r.enum) > 0:
		expected = "str"
	}
	if !present || len(m) != 2 || expected != "" && tag != expected {
		return fmt.Errorf("需要带正确 t、v 的 Value，类型为 %s", r.typ)
	}
	switch tag {
	case "bool":
		if _, ok := v.(bool); ok {
			return nil
		}
	case "str":
		if s, ok := v.(string); ok {
			if len(r.enum) > 0 && !slices.Contains(r.enum, s) {
				return fmt.Errorf("%s 枚举可选值: %q", base, r.enum)
			}
			return nil
		}
	case "ref":
		return checkRef(object(v), base, r.scopes)
	case "list":
		if values, ok := v.([]any); ok {
			r.typ = item
			for i, x := range values {
				if err := r.check(x); err != nil {
					return fmt.Errorf("[%d]: %w", i, err)
				}
			}
			return nil
		}
	case "map":
		if values := object(v); values != nil {
			for name, x := range values {
				if strings.EqualFold(name, "token") {
					return fmt.Errorf("不能传入 token 字段")
				}
				if err := r.check(x); err != nil {
					return fmt.Errorf("%q: %w", name, err)
				}
			}
			return nil
		}
	case "int", "float", "decimal", "rational":
		n := number(tag, v)
		if n == nil {
			return fmt.Errorf("无效的 %s 数值", tag)
		}
		// Compare exactly: a bound such as 2^53+1 must not round to 2^53.
		if r.min != nil {
			lo, ok := integer(r.min)
			if !ok || n.Cmp(new(big.Rat).SetInt64(lo)) < 0 {
				return fmt.Errorf("%s 需要满足 min=%v", tag, r.min)
			}
		}
		if r.max != nil {
			hi, ok := integer(r.max)
			if !ok || n.Cmp(new(big.Rat).SetInt64(hi)) > 0 {
				return fmt.Errorf("%s 需要满足 max=%v", tag, r.max)
			}
		}
		return nil
	}
	return fmt.Errorf("无效的 tagged Value，检查 t 和 v")
}

func integer(v any) (int64, bool) {
	switch n := v.(type) {
	case int:
		return int64(n), true
	case int64:
		return n, true
	case json.Number:
		i, err := n.Int64()
		return i, err == nil
	}
	return 0, false
}

func uint32Value(v any) bool {
	n, ok := integer(v)
	return ok && n >= 0 && n <= math.MaxUint32
}

func number(tag string, v any) *big.Rat {
	switch tag {
	case "int":
		if i, ok := integer(v); ok {
			return new(big.Rat).SetInt64(i)
		}
	case "float":
		switch f := v.(type) {
		case float64:
			return new(big.Rat).SetFloat64(f)
		case json.Number:
			if n, err := f.Float64(); err == nil {
				return new(big.Rat).SetFloat64(n)
			}
		default:
			if i, ok := integer(f); ok {
				return new(big.Rat).SetFloat64(float64(i))
			}
		}
	case "rational":
		if pair, ok := v.([]any); ok && len(pair) == 2 {
			a, b := bigint(pair[0]), bigint(pair[1])
			if a != nil && b != nil && b.Sign() != 0 {
				return new(big.Rat).SetFrac(a, b)
			}
		}
	case "decimal":
		m := object(v)
		scale, ok := integer(m["scale"])
		coeff := bigint(m["coeff"])
		if len(m) == 2 && ok && scale >= math.MinInt32 && scale <= math.MaxInt32 && coeff != nil {
			// Only comparison with i64 bounds is needed. Never allocate 10^scale
			// for an untrusted exponent; clamp beyond the integer range.
			scale = min(20, max(scale, -int64(coeff.BitLen()+1)))
			return new(big.Rat).Mul(new(big.Rat).SetInt(coeff), power10(scale))
		}
	}
	return nil
}
