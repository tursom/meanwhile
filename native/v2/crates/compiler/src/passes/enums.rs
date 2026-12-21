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
    let expanded = templates::expand(packs)?;
    let expanded_packs;
    let packs = if expanded.docs.is_empty() {
        packs
    } else {
        expanded_packs = Packages::new(&expanded.docs)?;
        &expanded_packs
    };
    // Dependency order guarantees the owner precedes all its extenders. Resolve
    // defaults and expressions only after every extension has been merged.
    for &doc in &packs.order {
        for (name, branches) in &doc.value_unions {
            let path = format!("value_unions.{name}");
            if !ident(name)
                || schema::Ty::parse(name).is_ok()
                || matches!(name.as_str(), "node" | "edge" | "Map" | "list" | "optional")
                || doc.components.contains_key(name)
                || doc.enums.contains_key(name)
                || doc.value_types.contains_key(name)
                || doc.value_templates.contains_key(name)
                || branches.len() < 2
            {
                return Err(at(invalid("invalid or conflicting union"), doc, &path));
            }
            let mut bound = BTreeMap::new();
            let mut seen = BTreeSet::new();
            for (key, target) in branches {
                let full = packs
                    .resolve(doc, target, |d, n| {
                        !n.contains("::") && d.value_types.contains_key(n)
                    })
                    .map_err(|e| at(e, doc, &path))?;
                if !ident(key) || !seen.insert(full.clone()) {
                    return Err(at(invalid("duplicate or invalid union branch"), doc, &path));
                }
                bound.insert(key.clone(), full);
            }
            plan.value_unions
                .insert(format!("{}.{name}", doc.pack.id), bound);
        }
        // 只先登记身份；所有包的名字可见后再绑定字段，避免依赖声明顺序。
        for (path, spec) in &doc.value_types {
            let (parent, name) = path
                .rsplit_once("::")
                .map_or((None, path.as_str()), |(p, n)| (Some(p), n));
            if path.len() > 128
                || !ident(name)
                || matches!(name, "optional" | "list" | "node" | "edge")
                || schema::Ty::parse(name).is_ok()
                || parent.is_some_and(|p| {
                    !doc.components.contains_key(p) && !doc.value_types.contains_key(p)
                })
                || doc.components.contains_key(path)
                || doc.enums.contains_key(path)
            {
                return Err(at(
                    invalid(format!("invalid or conflicting value component {path}")),
                    doc,
                    &format!("value_types.{path}"),
                ));
            }
            plan.value_types
                .insert(format!("{}.{path}", doc.pack.id), spec.clone());
        }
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
            let mut bound = plan.resolve_types_at(doc, |name, path| {
                if expanded
                    .arguments
                    .get(&doc.pack.id)
                    .and_then(|args| args.get(path))
                    .is_some_and(|arg| arg == name)
                {
                    return Ok(());
                }
                packs
                    .resolve(doc, name, |d, n| {
                        d.enums.contains_key(n)
                            || d.value_types.contains_key(n)
                            || d.value_unions.contains_key(n)
                    })
                    .map(|_| ())
            })?;
            for (name, spec) in &bound.value_types {
                plan.value_types
                    .insert(format!("{}.{name}", doc.pack.id), spec.clone());
            }
            if let Some(guide) = &mut bound.guide {
                guide::resolve(packs, doc, guide)?;
            }
            Ok(bound)
        })
        .collect()
}
