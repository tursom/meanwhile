mod access;
mod dag;
mod digest;
mod enums;
pub mod evolution;
mod expr;
mod lower;
pub mod migration;
mod schema;

use crate::PlanCache;
use dag::Packages;
use meanwhile_blueprint::*;
use meanwhile_model::*;
use std::collections::{BTreeMap, BTreeSet};
use std::sync::Arc;

type Check<T> = Result<T, KernelError>;

fn error(code: ErrorCode, message: impl Into<String>) -> KernelError {
    KernelError::new(code, message)
}

fn invalid(message: impl Into<String>) -> KernelError {
    error(ErrorCode::SchemaInvalid, message)
}

fn at(mut err: KernelError, doc: &BlueprintDoc, path: &str) -> KernelError {
    err.span.get_or_insert_with(|| doc.span(path));
    err
}

fn ident(name: &str) -> bool {
    !name.is_empty()
        && !name.as_bytes()[0].is_ascii_digit()
        && name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
}

pub(super) fn compile(
    docs: &[BlueprintDoc],
    inherited: Option<&BTreeMap<String, CompTypeId>>,
    cache: Option<&PlanCache>,
) -> Check<Arc<CompiledPackSet>> {
    let packs = Packages::new(docs)?;
    let input = digest::input_key(&packs)?;
    // Cold reopen supplies the complete table. Hash it directly so hits only
    // need the canonical documents and IDs. A miss must still validate every
    // slot. Partial inputs need allocation first to share the same cache key.
    let mut allocated = None;
    let key = match inherited {
        Some(source) if source.len() == docs.iter().map(|d| d.components.len()).sum::<usize>() => {
            digest::inherited(input, source)
        }
        Some(source) => {
            let layout = schema::layout(&packs, source)?;
            let digest = digest::inherited(input, &layout);
            allocated = Some(layout);
            digest
        }
        None => input,
    };
    let cached = cache.and_then(|c| c.lookup(key, None));
    let plan = match cached {
        Some(plan) => plan,
        None => {
            let layout = match allocated {
                Some(layout) => layout,
                None => schema::layout(&packs, inherited.unwrap_or(&BTreeMap::new()))?,
            };
            let plan = Arc::new(build(&packs, inherited.is_some(), layout)?);
            cache
                .and_then(|c| c.lookup(key, Some(plan.clone())))
                .unwrap_or(plan)
        }
    };
    // Canonical bytes exclude locations. A cache hit for a reformatted file
    // must not return the first caller's line numbers to the runtime.
    if cache.is_some() {
        let remap = |s: &SourceSpan| packs.docs[s.pack_id.as_str()].span(&s.rule);
        if plan
            .source_map
            .range(..0xc000_0000)
            .any(|(_, s)| remap(s) != *s)
        {
            let mut current = (*plan).clone();
            for span in current.source_map.values_mut() {
                *span = remap(span);
            }
            return Ok(Arc::new(current));
        }
    }
    Ok(plan)
}

fn build(
    packs: &Packages,
    inherited: bool,
    layout: BTreeMap<String, CompTypeId>,
) -> Check<CompiledPackSet> {
    let mut plan = CompiledPackSet {
        comp_by_name: layout,
        pack_order: packs
            .order
            .iter()
            .map(|doc| (doc.pack.id.clone(), doc.pack.version))
            .collect(),
        ..Default::default()
    };
    let mut docs = enums::bind(packs, &mut plan)?;
    let bound = Packages::new(&docs)?;
    schema::validate(&bound, &mut plan)?;
    evolution::validate(&bound, &plan)?;
    lower::lower(&bound, &mut plan)?;
    let program = digest::program(&mut docs)?;
    plan.pack_digest = if inherited {
        digest::inherited(program, &plan.comp_by_name)
    } else {
        program
    };
    Ok(plan)
}
