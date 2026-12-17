mod access;
mod dag;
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
    cache: Option<&PlanCache>,
) -> Check<Arc<CompiledPackSet>> {
    let packs = Packages::new(docs)?;
    let digest = lower::digest(&packs)?;
    let cached = cache.and_then(|c| c.lookup(digest, None));
    let plan = match cached {
        Some(plan) => plan,
        None => {
            let plan = Arc::new(build(&packs, digest)?);
            cache
                .and_then(|c| c.lookup(digest, Some(plan.clone())))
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

fn build(packs: &Packages, digest: Hash32) -> Check<CompiledPackSet> {
    let mut plan = CompiledPackSet {
        pack_digest: digest,
        pack_order: packs
            .order
            .iter()
            .map(|doc| (doc.pack.id.clone(), doc.pack.version))
            .collect(),
        ..Default::default()
    };
    let filters = access::validate(packs)?;
    schema::validate(packs, &filters, &mut plan)?;
    lower::lower(packs, &mut plan)?;
    Ok(plan)
}
