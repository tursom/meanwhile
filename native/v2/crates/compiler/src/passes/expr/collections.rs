//! Compile the reserved collection form. Only the bound item is local to the
//! two blocks; ordinary parameters and enclosing node/edge slots stay live.
use super::*;

impl Parser<'_, '_> {
    pub(super) fn collection(&mut self, dst: Reg, depth: usize) -> Parsed<Ty> {
        use AggregateKind::*;
        let Scope::Rules(packs) = self.out.scope else {
            return Err(bad("collection reads are forbidden here"));
        };
        if self.out.index_filter {
            return Err(bad("collection reads are forbidden in index filters"));
        }
        // Shared across parser frames, including inlined predicates.
        if self.out.in_scan {
            return Err(bad("nested collection scans are not supported"));
        }
        self.out.in_scan = true;
        let reducer = match self.take()? {
            "exists" => Exists,
            "forall" => All,
            "count" => Count,
            "sum" => Sum,
            "min" => Min,
            "max" => Max,
            _ => return Err(bad("unknown collection reducer")),
        };
        self.expect(",")?;
        let direction = match self.take()? {
            "nodes" => None,
            "out" => Some(Direction::Outgoing),
            "in" => Some(Direction::Incoming),
            "both" => Some(Direction::Both),
            _ => return Err(bad("unknown collection source")),
        };
        self.expect(",")?;
        let full = packs.component(self.doc, self.take()?)?;
        let component = self.out.plan.comp_by_name[&full];
        let schema = &self.out.plan.comp_schemas[&component];
        self.expect(",")?;
        if direction.is_some() {
            if schema.target == TargetKind::Node || !schema.edge_index {
                return Err(bad(
                    "relation collection requires an indexed edge component",
                ));
            }
            Ty::Ref(TargetKind::Node).expect(&self.expression(dst, 1, depth)?)?;
        } else {
            if schema.target == TargetKind::Edge {
                return Err(bad("node collection requires a node component"));
            }
            self.expect("true")?;
        }
        self.expect(",")?;
        let op = self.out.ops.len();
        self.out.emit(Jump(0))?;
        self.collection_body = true;
        Ty::Bool.expect(&self.expression(dst, 1, depth)?)?;
        self.out.emit(Return(dst))?;
        self.expect(",")?;
        let project = self.out.pc();
        let (result, initial) = if matches!(reducer, Exists | Count) {
            // The placeholder is not an expression. These reducers never
            // evaluate a projection, so there is no second block to bill.
            self.expect("true")?;
            if reducer == Exists {
                (Ty::Bool, Value::Bool(false))
            } else {
                (Ty::Int, Value::Int(0))
            }
        } else {
            let ty = self.expression(dst, 1, depth)?;
            self.out.emit(Return(dst))?;
            if reducer == All {
                Ty::Bool.expect(&ty)?;
                (Ty::Bool, Value::Bool(true))
            } else if !ty.numeric() {
                return Err(bad("collection projection must be a non-null number"));
            } else if reducer == Sum {
                let zero = match ty {
                    Ty::Int => Value::Int(0),
                    Ty::Float => Value::Float(Default::default()),
                    Ty::Decimal => Value::Decimal(Decimal40 {
                        coeff: 0.into(),
                        scale: 0,
                    }),
                    Ty::Rational => Value::Rational(Default::default()),
                    _ => unreachable!(),
                };
                (ty, zero)
            } else {
                (Ty::Optional(Box::new(ty)), Value::Null)
            }
        };
        self.expect(")")?;
        self.collection_body = false;
        self.out.in_scan = false;
        self.out.ops[op] = Collect {
            dst,
            source: direction.map(|d| (dst, d)),
            component,
            reducer,
            initial,
            project,
            resume: self.out.pc(),
        };
        Ok(result)
    }
}
