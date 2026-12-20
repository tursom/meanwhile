//! Digest-only encoding of a validated expression. Use the scalar compiler's
//! tokens, escape decoder, binding powers and left associativity. Postorder
//! avoids allocating (or recursively dropping) a tree for long infix chains.
use super::*;
use std::fmt::Write;

pub(in crate::passes) fn normalize(source: &mut ExprAst) -> Check<()> {
    let input = tokens(source).map_err(|e| *e)?;
    let mut tree = Tree {
        rest: &input,
        encoded: String::with_capacity(source.len()),
    };
    tree.expression(1, 0).map_err(|e| *e)?;
    if !tree.rest.is_empty() {
        return Err(*bad("unexpected trailing token"));
    }
    *source = tree.encoded;
    Ok(())
}

struct Tree<'a> {
    rest: &'a [&'a str],
    encoded: String,
}

impl<'a> Tree<'a> {
    fn take(&mut self) -> Parsed<&'a str> {
        let (token, rest) = self
            .rest
            .split_first()
            .ok_or_else(|| bad("expected token"))?;
        self.rest = rest;
        Ok(token)
    }

    // Each node carries a tag and a byte length. Strings can contain arbitrary
    // punctuation, whitespace and NULs; none can become part of the grammar.
    fn node(&mut self, tag: char, value: &str) {
        write!(self.encoded, "{tag}{}:{value}", value.len()).unwrap();
    }

    fn expression(&mut self, minimum: u8, depth: usize) -> Parsed<()> {
        // The validator consumes i64::MIN and decimal/rational literals as
        // atoms. Their syntactic operand adds one leaf here, not a VM frame.
        if depth > MAX_DEPTH + 1 {
            return Err(exhausted().into());
        }
        let token = self.take()?;
        match token {
            "(" => {
                self.expression(1, depth + 1)?;
                if self.take()? != ")" {
                    return Err(bad("expected closing parenthesis"));
                }
            }
            "not" | "-" => {
                let power = if token == "not" { NOT_POWER } else { NEG_POWER };
                self.expression(power, depth + 1)?;
                self.node('u', token);
            }
            _ if token.starts_with(['\'', '"']) => self.node('s', &string(token)?),
            _ if token.as_bytes()[0].is_ascii_digit() && token.contains(['.', 'e', 'E']) => {
                self.node(
                    'd',
                    &format!("{:016x}", float_literal(token)?.get().to_bits()),
                );
            }
            _ if token.as_bytes()[0].is_ascii_digit() => {
                let n = token.trim_start_matches('0');
                self.node('i', if n.is_empty() { "0" } else { n });
            }
            _ if self.rest.first() == Some(&"(") => {
                self.take()?;
                let mut arity = 0;
                if self.rest.first() != Some(&")") {
                    loop {
                        if (arity == 1 && matches!(token, "has" | "get"))
                            || (arity == 2 && token == "__mw_exists")
                            || (arity < 3 && token == "__mw_collect")
                        {
                            // A selector is a name, even if it spells a keyword.
                            let name = self.take()?;
                            self.node('m', name);
                        } else {
                            self.expression(1, depth + 1)?;
                        }
                        arity += 1;
                        if self.rest.first() != Some(&",") {
                            break;
                        }
                        self.take()?;
                    }
                }
                if self.take()? != ")" {
                    return Err(bad("expected end of call"));
                }
                write!(self.encoded, "c{arity}:").unwrap();
                self.node('f', token);
            }
            _ => self.node('v', token),
        }
        while let Some(&op) = self.rest.first() {
            let power = precedence(op);
            if power < minimum {
                break;
            }
            self.take()?;
            self.expression(power + 1, depth + 1)?;
            self.node('b', op);
        }
        Ok(())
    }
}
