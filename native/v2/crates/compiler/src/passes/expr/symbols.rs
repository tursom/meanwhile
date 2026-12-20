//! Reserved MW enum literals share the same encoding in expressions and cases.
use super::*;

impl Parser<'_, '_> {
    // The caller has consumed `__mw_enum(`. Neither argument is an expression.
    // Resolve the owner here, but let patterns check membership against the
    // subject's schema (which can be the source schema during migration).
    pub(super) fn enum_symbol(&mut self) -> Parsed<(String, Option<String>)> {
        let name = string(self.take()?)?;
        self.expect(",")?;
        let member = string(self.take()?)?;
        self.expect(")")?;
        if !ident(&member) {
            return Err(bad(format!("invalid enum member {member:?}")));
        }
        if name.is_empty() {
            return Ok((member, None));
        }

        // Short type names are local only, even with a single dependency.
        let full = if name.contains('.') {
            name
        } else {
            format!("{}.{name}", self.doc.pack.id)
        };
        if let Scope::Rules(packs) = self.out.scope {
            packs.resolve(self.doc, &full, |doc, key| doc.enums.contains_key(key))?;
        } else {
            // Evolution has only the locked document, as for component selectors.
            let (owner, _) = full.rsplit_once('.').unwrap();
            if owner != self.doc.pack.id && !self.doc.requires.iter().any(|dep| dep.id == owner) {
                return Err(bad(format!("enum outside evolution scope: {full}")));
            }
        }
        Ok((member, Some(full)))
    }

    pub(super) fn enum_literal(&mut self, dst: Reg) -> Parsed<Ty> {
        let (member, name) = self.enum_symbol()?;
        let ty = if let Some(full) = name {
            let spec = self
                .out
                .plan
                .enums
                .get(&full)
                .ok_or_else(|| bad(format!("unknown enum {full}")))?;
            if !spec.values.contains(&member) {
                return Err(bad(format!("unknown enum member {full}.{member}")));
            }
            Ty::parse(&full)?
        } else {
            Ty::EnumSymbols(Arc::new(BTreeSet::from([member.clone()])))
        };
        self.out.emit(LoadConst(dst, Value::Str(member)))?;
        Ok(ty)
    }
}
