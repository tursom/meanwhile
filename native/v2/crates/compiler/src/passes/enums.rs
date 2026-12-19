use super::*;

fn add_members(target: &mut CompiledEnum, values: &[String]) -> Check<()> {
    if values.is_empty() {
        return Err(invalid("expected at least one enum member"));
    }
    for value in values {
        if value.trim().is_empty() || !target.values.insert(value.clone()) {
            return Err(invalid(format!("empty or duplicate enum member {value:?}")));
        }
    }
    Ok(())
}

pub(super) fn bind(packs: &Packages, plan: &mut CompiledPackSet) -> Check<Vec<BlueprintDoc>> {
    // Dependency order guarantees the owner precedes all its extenders. Resolve
    // defaults and expressions only after every extension has been merged.
    for &doc in &packs.order {
        for (name, spec) in &doc.enums {
            let path = format!("enums.{name}");
            if !ident(name)
                || matches!(name.as_str(), "optional" | "list")
                || schema::Ty::parse(name).is_ok()
            {
                return Err(at(invalid("invalid or reserved enum name"), doc, &path));
            }
            let mut target = CompiledEnum {
                open: spec.open,
                values: BTreeSet::new(),
            };
            add_members(&mut target, &spec.values).map_err(|e| at(e, doc, &path))?;
            plan.enums.insert(format!("{}.{name}", doc.pack.id), target);
        }
        for (name, ext) in &doc.extend_enums {
            let path = format!("extend_enums.{name}");
            let locate = |e| at(e, doc, &path);
            if name
                .rsplit_once('.')
                .is_none_or(|(owner, _)| owner == doc.pack.id)
            {
                return Err(locate(invalid("expected a qualified enum in a dependency")));
            }
            packs
                .resolve(doc, name, |d, n| d.enums.contains_key(n))
                .map_err(locate)?;
            let target = plan
                .enums
                .get_mut(name)
                .ok_or_else(|| locate(invalid("unknown enum")))?;
            if !target.open {
                return Err(locate(invalid(format!("cannot extend closed enum {name}"))));
            }
            add_members(target, &ext.values).map_err(locate)?;
        }
    }
    packs
        .order
        .iter()
        .map(|doc| {
            let mut bound = plan.resolve_types_with(doc, |name| {
                packs
                    .resolve(doc, name, |d, n| d.enums.contains_key(n))
                    .map(|_| ())
            })?;
            if let Some(guide) = &mut bound.guide {
                guide::resolve(packs, doc, guide)?;
            }
            Ok(bound)
        })
        .collect()
}
