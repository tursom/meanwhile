use super::*;

#[cfg(test)]
mod tests;

pub(super) struct Packages<'a> {
    pub order: Vec<&'a BlueprintDoc>,
    pub docs: BTreeMap<&'a str, &'a BlueprintDoc>,
}

// Iterative DFS, also used for same-entity component prerequisites. Return the
// actual back edge, so a dependent outside the cycle isn't blamed for it.
pub(super) fn topo<K: Copy + Ord>(edges: &BTreeMap<K, BTreeSet<K>>) -> Result<Vec<K>, (K, K)> {
    let mut done = BTreeSet::new();
    let mut active = BTreeSet::new();
    let mut order = Vec::new();
    for &root in edges.keys() {
        if done.contains(&root) {
            continue;
        }
        active.insert(root);
        let mut stack = vec![(root, edges[&root].iter())];
        while let Some((node, deps)) = stack.last_mut() {
            if let Some(&next) = deps.next() {
                if done.contains(&next) {
                    continue;
                }
                if !active.insert(next) {
                    return Err((*node, next));
                }
                stack.push((next, edges[&next].iter()));
            } else {
                active.remove(node);
                done.insert(*node);
                order.push(*node);
                stack.pop();
            }
        }
    }
    Ok(order)
}

impl<'a> Packages<'a> {
    pub fn new(input: &'a [BlueprintDoc]) -> Check<Self> {
        let mut docs = BTreeMap::new();
        for doc in input {
            let id = doc.pack.id.as_str();
            if doc.format != "meanwhile.blueprint/2" {
                return Err(at(invalid("invalid blueprint format"), doc, "format"));
            }
            if !id.is_ascii() || !id.split('.').all(ident) || docs.insert(id, doc).is_some() {
                return Err(at(
                    invalid(format!("invalid or duplicate pack {id}")),
                    doc,
                    "pack.id",
                ));
            }
        }
        let mut edges = BTreeMap::new();
        for (&id, &doc) in &docs {
            let mut deps = BTreeSet::new();
            for (i, dep) in doc.requires.iter().enumerate() {
                if docs.get(dep.id.as_str()).map(|d| d.pack.version) != Some(dep.version)
                    || !deps.insert(dep.id.as_str())
                {
                    return Err(at(
                        invalid(format!(
                            "missing, mismatched or duplicate dependency {}/{}",
                            dep.id, dep.version
                        )),
                        doc,
                        &format!("requires.{i}"),
                    ));
                }
            }
            edges.insert(id, deps);
        }
        let ids = topo(&edges).map_err(|(from, to)| {
            let doc = docs[from];
            let i = doc.requires.iter().position(|d| d.id == to).unwrap();
            at(
                error(
                    ErrorCode::CycleDetected,
                    format!("cyclic dependency {from} -> {to}"),
                ),
                doc,
                &format!("requires.{i}"),
            )
        })?;
        Ok(Self {
            order: ids.iter().map(|id| docs[id]).collect(),
            docs,
        })
    }

    /// Resolve locally first, then in the transitive dependency closure only.
    /// Unrelated packs loaded in the same set cannot change a binding.
    pub fn resolve(
        &self,
        doc: &BlueprintDoc,
        name: &str,
        has: impl Fn(&BlueprintDoc, &str) -> bool,
    ) -> Check<String> {
        let (owner, local) = name
            .rsplit_once('.')
            .map_or((None, name), |(p, n)| (Some(p), n));
        let matches = |d: &BlueprintDoc| owner.is_none_or(|p| p == d.pack.id) && has(d, local);
        if matches(doc) {
            return Ok(format!("{}.{local}", doc.pack.id));
        }
        let mut seen = BTreeSet::new();
        let mut pending = vec![doc];
        let mut found = None;
        while let Some(d) = pending.pop() {
            for dep in &d.requires {
                if !seen.insert(&dep.id) {
                    continue;
                }
                let next = self.docs[dep.id.as_str()];
                if matches(next) && found.replace(format!("{}.{local}", dep.id)).is_some() {
                    return Err(invalid(format!("ambiguous reference {name}")));
                }
                pending.push(next);
            }
        }
        found.ok_or_else(|| invalid(format!("unresolved reference {name}")))
    }

    pub fn component(&self, doc: &BlueprintDoc, name: &str) -> Check<String> {
        self.resolve(doc, name, |d, n| d.components.contains_key(n))
    }
}
