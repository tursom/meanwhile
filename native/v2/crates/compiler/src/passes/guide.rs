//! Bind guide names in their declaring package, then merge the focus frame
//! before lowering any conditions. Check entry points against the final plans.
use super::{expr::Env, schema::Ty, *};

#[cfg(test)]
mod tests;

fn bad(message: impl Into<String>) -> KernelError {
    error(ErrorCode::CompileError, message)
}

pub(super) fn resolve(packs: &Packages, doc: &BlueprintDoc, g: &mut PackGuide) -> Check<()> {
    let query = |name: &mut String, path: &str| -> Check<()> {
        *name = packs
            .resolve(doc, name, |d, n| {
                d.queries.contains_key(n) || d.views.contains_key(n)
            })
            .map_err(|e| at(e, doc, path))?;
        Ok(())
    };
    for (name, spec) in &mut g.focus {
        let path = format!("guide.focus.{name}");
        // As for fields and parameters, only a local enum can use a short name.
        let leaf = spec
            .ty
            .strip_prefix("optional(")
            .and_then(|s| s.strip_suffix(')'));
        let ty = leaf.unwrap_or(&spec.ty);
        if doc.enums.contains_key(ty) || ty.contains('.') {
            let full = packs
                .resolve(doc, ty, |d, n| d.enums.contains_key(n))
                .map_err(|e| at(e, doc, &format!("{path}.type")))?;
            spec.ty = if leaf.is_some() {
                format!("optional({full})")
            } else {
                full
            };
        }
        if let Some(from) = &mut spec.from_query {
            query(from, &format!("{path}.from_query"))?;
        }
    }
    for (i, name) in g.entry.iter_mut().enumerate() {
        query(name, &format!("guide.entry.{i}"))?;
    }
    for (key, lens) in &mut g.lenses {
        let path = format!("guide.lenses.{key}");
        if !ident(key) {
            return Err(at(bad("invalid lens name"), doc, &path));
        }
        for (i, name) in lens.views.iter_mut().enumerate() {
            query(name, &format!("{path}.views.{i}"))?;
        }
    }
    for (name, guide) in std::mem::take(&mut g.components) {
        let path = format!("guide.components.{name}");
        let full = packs
            .resolve(doc, &name, |owner, local| {
                owner.components.contains_key(local)
                    || (owner.value_types.contains_key(local)
                        && (!local.contains("::") || owner.pack.id == doc.pack.id))
            })
            .map_err(|e| at(e, doc, &path))?;
        let (owner, key) = full.rsplit_once('.').unwrap();
        let owner = packs.docs[owner];
        let fields = match owner.components.get(key) {
            Some(component) => &component.fields,
            None => &owner.value_types[key].fields,
        };
        for field in guide.fields.keys() {
            if !fields.contains_key(field) {
                return Err(at(
                    bad(format!("unknown field {full}.{field}")),
                    doc,
                    &format!("{path}.fields.{field}"),
                ));
            }
        }
        if g.components.insert(full, guide).is_some() {
            return Err(at(bad("duplicate component guide"), doc, &path));
        }
    }
    Ok(())
}

fn focus_type(spec: &FocusVarSpec, enums: &EnumTable) -> Check<Ty> {
    let ty = Ty::parse(&spec.ty)?;
    match ty.required() {
        // The scope for an entity ID is supplied by the caller, not a schema default.
        Ty::Ref(_) => {
            if let Some(value) = &spec.default {
                if value.as_str().is_none_or(str::is_empty)
                    && !(matches!(ty, Ty::Optional(_)) && value.is_null())
                {
                    return Err(bad("expected an entity ID as focus default"));
                }
            }
        }
        Ty::Bool | Ty::Int | Ty::Float | Ty::Str | Ty::Enum(_) => {
            schema::validate_field(
                &FieldSchema {
                    ty: spec.ty.clone(),
                    default: spec.default.clone(),
                    min: None,
                    max: None,
                },
                enums,
            )?;
        }
        _ => return Err(bad(format!("invalid focus type {}", spec.ty))),
    }
    Ok(ty)
}

pub(super) fn collect(packs: &Packages, enums: &EnumTable) -> Check<(CompiledGuide, Env)> {
    let mut compiled = CompiledGuide::default();
    for &doc in &packs.order {
        let Some(g) = &doc.guide else { continue };
        for (name, spec) in &g.focus {
            let locate = |e| at(e, doc, &format!("guide.focus.{name}"));
            // Keep standard documents subject to the same restrictions as .mw parameters.
            if !ident(name)
                || name.starts_with("__mw_")
                || matches!(
                    name.as_str(),
                    "true"
                        | "false"
                        | "null"
                        | "and"
                        | "or"
                        | "not"
                        | "match"
                        | "exists"
                        | "self"
                        | "node"
                        | "edge"
                        | "event"
                        | "acc"
                )
            {
                return Err(locate(bad(format!(
                    "invalid or reserved focus name {name}"
                ))));
            }
            let ty = focus_type(spec, enums).map_err(locate)?;
            if let Some(old) = compiled.focus.get_mut(name) {
                if Ty::parse(&old.ty)? != ty {
                    return Err(locate(bad(format!(
                        "incompatible focus types for {name}: {} and {}",
                        old.ty, spec.ty
                    ))));
                }
                if spec.default.is_some() {
                    old.default.clone_from(&spec.default);
                }
                if spec.from_query.is_some() {
                    old.from_query.clone_from(&spec.from_query);
                }
            } else {
                compiled.focus.insert(name.clone(), spec.clone());
            }
        }
    }
    // Topological order determines overrides; the final sorted keys determine
    // slot numbers, exactly as for the normal parameter environment.
    let params: Params = compiled
        .focus
        .iter()
        .map(|(k, v)| (k.clone(), v.ty.clone()))
        .collect();
    let mut env = Env::new(&params, false)?;
    env.focus_only = true;
    compiled.focus_order = params.into_keys().collect();
    Ok((compiled, env))
}

// Unicode 16 Script=Han (not the narrower identifier alphabet). Alias length
// is measured in scalar values, including supplementary-plane characters.
fn valid_alias(alias: &str) -> bool {
    fn han(c: char) -> bool {
        matches!(c as u32,
            0x2e80..=0x2e99 | 0x2e9b..=0x2ef3 | 0x2f00..=0x2fd5 | 0x3005 | 0x3007
            | 0x3021..=0x3029 | 0x3038..=0x303b | 0x3400..=0x4dbf | 0x4e00..=0x9fff
            | 0xf900..=0xfa6d | 0xfa70..=0xfad9 | 0x16fe2..=0x16fe3 | 0x16ff0..=0x16ff1
            | 0x20000..=0x2a6df | 0x2a700..=0x2b739 | 0x2b740..=0x2b81d | 0x2b820..=0x2cea1
            | 0x2ceb0..=0x2ebe0 | 0x2ebf0..=0x2ee5d | 0x2f800..=0x2fa1d | 0x30000..=0x3134a
            | 0x31350..=0x323af)
    }
    !alias.is_empty()
        && alias.chars().enumerate().all(|(i, c)| {
            i < 64
                && (c.is_ascii_alphanumeric()
                    || c == '_'
                    || (i > 0 && matches!(c, '.' | '-'))
                    || han(c))
        })
}

fn alias(
    aliases: &mut BTreeMap<String, String>,
    name: &str,
    full: &str,
    packs: &Packages,
    action: bool,
) -> Check<()> {
    if !valid_alias(name) {
        return Err(bad(format!("invalid guide alias {name:?}")));
    }
    let conflict = name.rsplit_once('.').is_some_and(|(owner, key)| {
        packs.docs.get(owner).is_some_and(|d| {
            if action {
                d.actions.contains_key(key)
            } else {
                d.queries.contains_key(key) || d.views.contains_key(key)
            }
        })
    });
    if conflict || aliases.insert(name.into(), full.into()).is_some() {
        return Err(bad(format!("duplicate or conflicting guide alias {name}")));
    }
    Ok(())
}

// Materialize implicit bindings as well: consumers should never have to guess
// whether a same-name focus value can be passed to an operation.
fn bindings(
    compiled: &CompiledGuide,
    enums: &EnumTable,
    params: &Params,
    labels: &BTreeMap<String, String>,
    bind: &mut BTreeMap<String, String>,
    locate: impl Fn(KernelError, &'static str) -> KernelError,
) -> Check<()> {
    for (field, keys) in [("params", labels.keys()), ("bind", bind.keys())] {
        for key in keys {
            if !params.contains_key(key) {
                return Err(locate(bad(format!("unknown guide parameter {key}")), field));
            }
        }
    }
    for (key, ty) in params {
        let explicit = bind.get(key);
        let name = explicit.unwrap_or(key);
        let Some(spec) = compiled.focus.get(name) else {
            if explicit.is_some() {
                return Err(locate(
                    bad(format!("unknown focus variable {name} for {key}")),
                    "bind",
                ));
            }
            continue;
        };
        // An optional focus can supply T only when the runtime value is non-null.
        if Ty::parse(ty)?.accepts(Ty::parse(&spec.ty)?.required(), enums) {
            if explicit.is_none() {
                bind.insert(key.clone(), key.clone());
            }
        } else if explicit.is_some() {
            return Err(locate(
                bad(format!(
                    "cannot bind focus {name}: {} to {key}: {ty}",
                    spec.ty
                )),
                "bind",
            ));
        }
    }
    Ok(())
}

pub(super) fn finish(
    packs: &Packages,
    plan: &mut CompiledPackSet,
    mut compiled: CompiledGuide,
) -> Check<()> {
    let lenses: BTreeSet<_> = compiled
        .packs
        .values()
        .flat_map(|p| p.lenses.keys())
        .collect();
    let mut present = !compiled.packs.is_empty();
    for (full, op) in &mut plan.actions {
        if op.guide.is_none() && compiled.focus.is_empty() {
            continue;
        }
        let (owner, name) = full.rsplit_once('.').unwrap();
        let locate = |e, key| at(e, packs.docs[owner], &format!("actions.{name}.guide.{key}"));
        let mut g = op.guide.take().unwrap_or_default();
        if let Some(key) = &g.lens {
            if !lenses.contains(key) {
                return Err(locate(bad(format!("unknown lens {key}")), "lens"));
            }
        }
        if let Some(key) = &g.alias {
            alias(&mut compiled.action_aliases, key, full, packs, true)
                .map_err(|e| locate(e, "alias"))?;
        }
        bindings(
            &compiled,
            &plan.enums,
            &op.params,
            &g.params,
            &mut g.bind,
            locate,
        )?;
        if g != ActionGuide::default() {
            op.guide = Some(g);
            present = true;
        }
    }
    for (kind, table) in [("queries", &mut plan.queries), ("views", &mut plan.views)] {
        for (full, op) in table {
            if op.guide.is_none() && compiled.focus.is_empty() {
                continue;
            }
            let (owner, name) = full.rsplit_once('.').unwrap();
            let locate = |e, key| at(e, packs.docs[owner], &format!("{kind}.{name}.guide.{key}"));
            let mut g = op.guide.take().unwrap_or_default();
            if let Some(key) = &g.alias {
                alias(&mut compiled.query_aliases, key, full, packs, false)
                    .map_err(|e| locate(e, "alias"))?;
            }
            bindings(
                &compiled,
                &plan.enums,
                &op.params,
                &g.params,
                &mut g.bind,
                locate,
            )?;
            if g != ViewGuide::default() {
                op.guide = Some(g);
                present = true;
            }
        }
    }
    if !compiled.packs.is_empty() {
        check_queries(packs, plan, &compiled)?;
    }
    plan.guide = present.then_some(compiled);
    Ok(())
}

fn check_queries(packs: &Packages, plan: &CompiledPackSet, compiled: &CompiledGuide) -> Check<()> {
    // Many lenses and candidate sources may share a single wide query. Inspect
    // its parameter table once, only if it is actually referenced.
    let mut checked = BTreeMap::new();
    for (id, g) in &compiled.packs {
        let doc = packs.docs[id.as_str()];
        let mut check = |full: &str, path: &str, candidate: Option<&str>| {
            let (name, query) = plan
                .queries
                .get_key_value(full)
                .or_else(|| plan.views.get_key_value(full))
                .ok_or_else(|| at(bad(format!("unknown query or view {full}")), doc, path))?;
            let inputs = match checked.entry(name) {
                std::collections::btree_map::Entry::Occupied(entry) => entry.into_mut(),
                std::collections::btree_map::Entry::Vacant(entry) => {
                    let mut inputs = BTreeSet::new();
                    for (key, ty) in &query.params {
                        if let Some(input) = query.guide.as_ref().and_then(|g| g.bind.get(key)) {
                            inputs.insert(input.as_str());
                        } else if !matches!(Ty::parse(ty)?, Ty::Optional(_)) {
                            return Err(at(
                                bad(format!("{full} requires unbound parameter {key}")),
                                doc,
                                path,
                            ));
                        }
                    }
                    entry.insert(inputs)
                }
            };
            if let Some(key) = candidate.filter(|key| inputs.contains(key)) {
                return Err(at(
                    bad(format!(
                        "candidate query {full} depends on its own focus {key}"
                    )),
                    doc,
                    path,
                ));
            }
            Ok(())
        };
        for (i, name) in g.entry.iter().enumerate() {
            check(name, &format!("guide.entry.{i}"), None)?;
        }
        for (key, lens) in &g.lenses {
            for (i, name) in lens.views.iter().enumerate() {
                check(name, &format!("guide.lenses.{key}.views.{i}"), None)?;
            }
        }
        for (key, focus) in &g.focus {
            if let Some(from) = &focus.from_query {
                check(from, &format!("guide.focus.{key}.from_query"), Some(key))?;
            }
        }
    }
    Ok(())
}
