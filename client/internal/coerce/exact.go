package coerce

import (
	"encoding/binary"
	"fmt"
	"math"
	"math/big"
	"regexp"
	"strconv"
	"strings"
)

// num-bigint encodes integers as [sign, little-endian u32 limbs].
func limbs(n *big.Int) []any {
	words := make([]any, (n.BitLen()+31)/32)
	b := n.FillBytes(make([]byte, 4*len(words)))
	for i := range words {
		words[i] = int64(binary.BigEndian.Uint32(b[len(b)-4*(i+1):]))
	}
	return []any{n.Sign(), words}
}

func bigint(v any) *big.Int {
	pair, ok := v.([]any)
	if !ok || len(pair) != 2 {
		return nil
	}
	sign, valid := integer(pair[0])
	words, ok := pair[1].([]any)
	if !ok || !valid || sign < -1 || sign > 1 {
		return nil
	}
	b := make([]byte, 4*len(words))
	for i, word := range words {
		n, ok := integer(word)
		if !ok || n < 0 || n > math.MaxUint32 {
			return nil
		}
		binary.BigEndian.PutUint32(b[len(b)-4*(i+1):], uint32(n))
	}
	n := new(big.Int).SetBytes(b)
	if sign < 0 {
		n.Neg(n)
	}
	if int64(n.Sign()) != sign {
		return nil
	}
	return n
}

var fraction = regexp.MustCompile(`^[+-]?[0-9]+(/[0-9]+)?$`)

func exactLiteral(tag, s string) (map[string]any, error) {
	if tag == "rational" {
		if fraction.MatchString(s) {
			a, b, slash := strings.Cut(s, "/")
			if !slash {
				b = "1"
			}
			n, _ := new(big.Int).SetString(a, 10)
			d, _ := new(big.Int).SetString(b, 10)
			if d.Sign() > 0 {
				return box(tag, []any{limbs(n), limbs(d)}), nil
			}
		}
		return nil, fmt.Errorf("rational 需要整数或分数，如 2/3，分母须为正整数")
	}
	if !numeric.MatchString(s) {
		return nil, fmt.Errorf("decimal 需要十进制数")
	}
	var scale int64
	if i := strings.IndexAny(s, "eE"); i >= 0 {
		var err error
		scale, err = strconv.ParseInt(s[i+1:], 10, 32)
		if err != nil {
			return nil, fmt.Errorf("decimal 指数越界")
		}
		s = s[:i]
	}
	whole, part, _ := strings.Cut(s, ".")
	scale -= int64(len(part))
	coeff, ok := new(big.Int).SetString(whole+part, 10)
	if !ok || scale < math.MinInt32 {
		return nil, fmt.Errorf("decimal 超出范围")
	}
	return box(tag, map[string]any{"coeff": limbs(coeff), "scale": scale}), nil
}

func power10(scale int64) *big.Rat {
	if scale < 0 {
		return new(big.Rat).Inv(power10(-scale))
	}
	return new(big.Rat).SetInt(new(big.Int).Exp(big.NewInt(10), big.NewInt(scale), nil))
}
