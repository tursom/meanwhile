use super::*;

#[test]
fn exhaustive_three_vertex_graphs_agree_with_transitive_closure() {
    for mask in 0..512 {
        let edges: BTreeMap<usize, BTreeSet<usize>> = (0..3)
            .map(|i| {
                (
                    i,
                    (0..3).filter(|j| mask & (1 << (3 * i + j)) != 0).collect(),
                )
            })
            .collect();
        let mut reach = [[false; 3]; 3];
        for (&i, targets) in &edges {
            for &j in targets {
                reach[i][j] = true;
            }
        }
        for k in 0..3 {
            for i in 0..3 {
                for j in 0..3 {
                    reach[i][j] |= reach[i][k] && reach[k][j];
                }
            }
        }
        match topo(&edges) {
            Ok(order) => {
                assert_eq!(order.len(), 3);
                for (idx, i) in order.iter().enumerate() {
                    assert!(!reach[*i][*i]);
                    assert!(edges[i].iter().all(|j| order[..idx].contains(j)));
                }
            }
            Err((a, b)) => assert!(edges[&a].contains(&b) && reach[b][a]),
        }
    }
}

#[test]
fn deep_dependency_chains_do_not_recurse() {
    let mut edges: BTreeMap<_, _> = (0..10000).map(|i| (i, BTreeSet::from([i + 1]))).collect();
    edges.insert(10000, BTreeSet::new());
    assert!(topo(&edges).unwrap().into_iter().eq((0..=10000).rev()));
}
