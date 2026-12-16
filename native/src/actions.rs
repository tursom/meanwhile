//! Claims are on world facts, not on the projection through which they were read.
use std::collections::{BTreeMap, BTreeSet};

pub type Claim = (String, String);

#[derive(Default)]
struct Index<'a>(BTreeMap<&'a str, BTreeSet<&'a str>>);

impl<'a> Index<'a> {
    fn build(rows: &'a [Claim]) -> Self {
        let mut index = Self::default();
        for (owner, path) in rows {
            index.0.entry(owner).or_default().insert(path);
        }
        index
    }
    fn matches(&self, (owner, path): &Claim) -> bool {
        let Some(keys) = self.0.get(owner.as_str()) else {
            return false;
        };
        if path == "*" || keys.contains("*") || keys.contains(path.as_str()) {
            return true;
        }
        if path
            .match_indices('.')
            .any(|(end, _)| keys.contains(&path[..end]))
        {
            return true;
        }
        let prefix = format!("{path}.");
        keys.range(prefix.as_str()..)
            .next()
            .is_some_and(|k| k.starts_with(&prefix))
    }
}

pub fn validate(
    writes: Vec<Claim>,
    scheduled: Vec<Claim>,
    reads: Vec<Claim>,
    forbidden: Vec<Claim>,
) -> Result<(), String> {
    let index = Index::build(&forbidden);
    let writes: BTreeSet<_> = writes.into_iter().collect();
    let scheduled: BTreeSet<_> = scheduled.into_iter().collect();
    let touched: BTreeSet<_> = writes.iter().chain(&scheduled).chain(&reads).collect();
    for claim in touched {
        let (owner, field) = claim;
        if index.matches(claim) {
            return Err(format!("动作与本轮写入冲突：{owner}.{field}"));
        }
        if writes.contains(claim) && scheduled.contains(claim) {
            return Err(format!("动作与定时变换冲突：{owner}.{field}"));
        }
    }
    Ok(())
}

pub fn overlaps(manual: Vec<Claim>, targets: Vec<Claim>) -> Vec<Claim> {
    let index = Index::build(&targets);
    manual
        .into_iter()
        .filter(|x| index.matches(x))
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    fn key(field: &str) -> Claim {
        ("a".into(), field.into())
    }
    #[test]
    fn conflicts_respect_boundaries_and_roles() {
        for (a, b) in [
            ("body", "body.health"),
            ("body.health", "body"),
            ("body", "*"),
            ("*", "body"),
            ("body", "body"),
        ] {
            assert!(validate(vec![], vec![], vec![key(a)], vec![key(b)]).is_err());
        }
        assert!(validate(
            vec![key("body")],
            vec![],
            vec![],
            vec![key("bodyguard"), ("b".into(), "*".into())]
        )
        .is_ok());
        assert!(validate(vec![key("body")], vec![key("body")], vec![], vec![]).is_err());
        assert_eq!(
            overlaps(vec![key("a"), key("a"), key("x")], vec![key("a.b")]),
            vec![key("a")]
        );
    }
}
