use super::*;

impl Parser<'_, '_> {
    pub(super) fn relation(&mut self, name: &str, dst: Reg, depth: usize) -> Parsed<Ty> {
        let Scope::Rules(packs) = self.out.scope else {
            return Err(bad("relation reads are forbidden here"));
        };
        // Check the root environment, even inside inlined predicates. Index
        // membership cannot depend on changes to another entity.
        if self.out.index_filter {
            return Err(bad("relation reads are forbidden in index filters"));
        }
        if name != "__mw_exists" {
            Ty::Ref(TargetKind::Edge).expect(&self.expression(dst, 1, depth)?)?;
            self.expect(")")?;
            self.out.emit(if name == "__mw_source" {
                EdgeSource(dst, dst)
            } else {
                EdgeTarget(dst, dst)
            })?;
            return Ok(Ty::Ref(TargetKind::Node));
        }

        if self.out.in_exists {
            return Err(bad("nested exists is not supported"));
        }
        self.out.in_exists = true;
        let target = reg(dst, 1)?;
        for arg in [dst, target] {
            Ty::Ref(TargetKind::Node).expect(&self.expression(arg, 1, depth)?)?;
            self.expect(",")?;
        }
        let full = packs.component(self.doc, self.take()?)?;
        let comp = self.out.plan.comp_by_name[&full];
        let schema = &self.out.plan.comp_schemas[&comp];
        if schema.target == TargetKind::Node || !schema.edge_index {
            return Err(bad("exists requires an indexed edge component"));
        }
        self.expect(",")?;
        // The VM captures both endpoints before entering this block. Reuse
        // dst and higher scratch registers, keeping outer bindings below dst.
        let op = self.out.ops.len();
        self.out.emit(Jump(0))?;
        self.edge_filter = true;
        Ty::Bool.expect(&self.expression(dst, 1, depth)?)?;
        self.edge_filter = false;
        self.expect(")")?;
        self.out.emit(Return(dst))?;
        self.out.ops[op] = EdgeExists(dst, dst, target, comp, self.out.pc());
        self.out.in_exists = false;
        Ok(Ty::Bool)
    }
}

#[test]
fn relation_calls_require_known_kinds_index_and_boolean_filter() {
    let mut doc = BlueprintDoc::from_yaml(
        r#"format: meanwhile.blueprint/2
pack: {id: p, version: 1}
components:
  Link: {target: edge, edge_index: true}
  Plain: {target: edge}
  Label: {target: node}
predicates:
  Test:
    params: {n: 'ref(node)', e: 'ref(edge)', r: ref}
    expr: 'true'
"#,
    )
    .unwrap();
    for expr in [
        "__mw_source(n)",
        "__mw_target(r)",
        "__mw_target(e, n)",
        "__mw_exists(e, n, Link, true)",
        "__mw_exists(n, r, Link, true)",
        "__mw_exists(n, n, Label, true)",
        "__mw_exists(n, n, Plain, true)",
        "__mw_exists(n, n, Link, 1)",
        "__mw_exists(n, n, Link, __mw_exists(n, n, Link, true))",
    ] {
        doc.predicates.get_mut("Test").unwrap().expr = expr.into();
        let errors = crate::compile_pack_set(std::slice::from_ref(&doc)).expect_err(expr);
        assert_eq!(errors[0].code, ErrorCode::CompileError, "{expr}");
    }
}
