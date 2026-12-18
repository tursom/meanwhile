//! Offline diagnostics only. Never cache or return the permissively lowered program.
use super::*;
use sha2::{Digest, Sha256};

pub struct Inspection {
    pub issues: Vec<KernelError>,
    /// (calling package, source spelling) -> qualified search index before edits.
    pub searches: BTreeMap<(String, String), String>,
    /// Only the metadata needed to authenticate a pre-upgrade store.
    pub legacy: CompiledPackSet,
}

pub fn inspect(docs: &[BlueprintDoc]) -> Result<Inspection, KernelError> {
    let packs = Packages::new(docs)?;
    digest::input_key(&packs)?; // same depth and byte limits as strict compilation
    let mut plan = CompiledPackSet {
        comp_by_name: schema::layout(&packs, &BTreeMap::new())?,
        ..Default::default()
    };
    let bound = enums::bind(&packs, &mut plan)?;
    let bound = Packages::new(&bound)?;
    schema::validate(&bound, &mut plan)?;
    evolution::validate(&bound, &plan)?;
    let mut issues = vec![];
    lower::lower_with_diagnostics(&bound, &mut plan, Some(&mut issues))?;
    let mut searches = BTreeMap::new();
    let mut legacy = CompiledPackSet {
        enums: plan.enums,
        ..Default::default()
    };
    let mut hash = Sha256::new();
    let mut ids = BTreeMap::new();
    for &doc in &packs.order {
        let owner = &doc.pack.id;
        for query in doc.queries.values().chain(doc.views.values()) {
            for stmt in &query.body {
                if let QueryStmt::TextSearch { index, .. }
                | QueryStmt::SemanticSearch { index, .. } = stmt
                {
                    let full =
                        packs.resolve(doc, index, |d, n| d.search_indexes.contains_key(n))?;
                    searches.insert((owner.clone(), index.clone()), full);
                }
            }
        }
        // c68f2c3 and 5200303 numbered in dependency order, then local name.
        let bytes = doc.canonical_bytes();
        hash.update((bytes.len() as u64).to_be_bytes());
        hash.update(bytes);
        legacy.pack_order.push((owner.clone(), doc.pack.version));
        for name in doc.components.keys() {
            let full = format!("{owner}.{name}");
            let old = CompTypeId(ids.len() as u32);
            ids.insert(plan.comp_by_name[&full], old);
            legacy.comp_by_name.insert(full, old);
        }
    }
    for (current, mut schema) in plan.comp_schemas {
        for dep in &mut schema.requires {
            *dep = ids[dep];
        }
        legacy.comp_schemas.insert(ids[&current], schema);
    }
    legacy.pack_digest = Hash32(hash.finalize().into());
    Ok(Inspection {
        issues,
        searches,
        legacy,
    })
}
