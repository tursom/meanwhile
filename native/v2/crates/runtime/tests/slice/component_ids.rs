use super::*;

#[test]
fn mixed_or_and_high_primary_survive_reopen_and_redaction() {
    let names = (0..128).map(|n| format!("E{n:03}")).collect::<Vec<_>>();
    let defs = names
        .iter()
        .map(|name| format!("  {name}: {{target: edge, edge_index: true}}\n"))
        .collect::<String>();
    let c = Case::new(&[&format!(
        "format: meanwhile.blueprint/2
pack: {{id: edges, version: 1}}
components:
{defs}  Z: {{target: edge, edge_index: true}}
queries:
  Low:
    params: {{root: 'ref(node)'}}
    body:
      - op: graph_op
        seed: root
        graph: {{op: neighbors, direction: outgoing, edge_filter: {{required_any: [{}]}}, limit: 8}}
  Mixed:
    params: {{root: 'ref(node)'}}
    body:
      - op: graph_op
        seed: root
        graph: {{op: neighbors, direction: outgoing, edge_filter: {{required_any: [E127, Z]}}, limit: 8}}
  High:
    params: {{root: 'ref(node)'}}
    body:
      - op: graph_op
        seed: root
        graph: {{op: neighbors, direction: outgoing, edge_filter: {{primary_comp: Z, required_all: [Z]}}, limit: 8}}",
        names.join(", ")
    )]);
    assert_eq!(c.id("edges.Z"), CompTypeId(128));
    c.seed(vec![
        c.put("a", []),
        c.put("b", []),
        c.put("c", []),
        c.put("d", []),
        c.edge("ab", "a", "b", "edges.E127", map([])),
        c.edge("ac", "a", "c", "edges.Z", map([])),
        c.edge("ad", "a", "d", "edges.E000", map([])),
    ]);
    let c = reopen(c);
    let read = |name| query(name, [("root", node("a"))]);
    assert_eq!(c.data(read("edges.Low")), List(vec![node("b"), node("d")]));
    assert_eq!(
        c.data(read("edges.Mixed")),
        List(vec![node("b"), node("c")])
    );
    assert_eq!(c.data(read("edges.High")), List(vec![node("c")]));
    for (hidden, remaining) in [("edges.Z", "b"), ("edges.E127", "c")] {
        let mut req = read("edges.Mixed");
        req.token
            .scope_grants
            .get_mut(&scope())
            .unwrap()
            .hidden_comps
            .insert(c.id(hidden));
        assert_eq!(c.data(req), List(vec![node(remaining)]));
    }
}

#[test]
fn old_dense_pack_lock_is_rejected_even_with_identical_schemas() {
    use sha2::{Digest, Sha256};
    let src = "format: meanwhile.blueprint/2
pack: {id: edges, version: 1}
components: {A: {target: edge}, B: {target: edge}}";
    let c = Case::new(&[src]);
    let bytes = BlueprintDoc::from_yaml(src).unwrap().canonical_bytes();
    let mut legacy = (*c.packs).clone();
    legacy.pack_digest = Hash32(
        Sha256::new()
            .chain_update((bytes.len() as u64).to_be_bytes())
            .chain_update(bytes)
            .finalize()
            .into(),
    );
    let (old, _dir) = backend(&legacy, vec![]);
    let err =
        c.rt.query(&old, &c.packs, query("edges.Missing", []))
            .unwrap_err();
    assert_eq!(err.code, ErrorCode::VersionConflict);
}
