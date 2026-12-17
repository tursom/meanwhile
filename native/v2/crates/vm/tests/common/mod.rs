use meanwhile_blueprint::{ExprOp, ExprPlan};
use meanwhile_model::{
    BudgetMeter, CompTypeId, EdgeId, EntityId, EntityRef, ErrorCode, KernelError, NodeId,
    OverlayId, Value,
};
use meanwhile_vm::{EvalContext, ScalarVm};
use std::cell::Cell;

#[derive(Default)]
pub struct Context {
    pub reads: Cell<usize>,
}

impl EvalContext for Context {
    fn param(&self, idx: u16) -> Option<&Value> {
        match idx {
            255 => Some(&Value::Int(12)),
            300 => Some(&Value::Int(13)),
            _ => None,
        }
    }

    fn event_field(&self, idx: u16) -> Option<&Value> {
        match idx {
            300 => Some(&Value::Int(14)),
            _ => None,
        }
    }

    fn current_node(&self) -> Option<EntityRef> {
        Some(EntityRef::Ephemeral {
            overlay: OverlayId(0),
            id: EntityId::Node(NodeId("n".into())),
        })
    }

    fn current_edge(&self) -> Option<EntityRef> {
        Some(EntityRef::Ephemeral {
            overlay: OverlayId(0),
            id: EntityId::Edge(EdgeId("e".into())),
        })
    }

    fn accumulator(&self) -> Option<&Value> {
        Some(&Value::Int(15))
    }

    fn has_comp(&self, target: EntityRef, comp: CompTypeId) -> Result<bool, KernelError> {
        self.reads.set(self.reads.get() + 1);
        Ok(Some(target) == self.current_node() && comp == CompTypeId(9))
    }

    fn get_field(
        &self,
        target: EntityRef,
        comp: CompTypeId,
        field: &str,
    ) -> Result<Value, KernelError> {
        self.reads.set(self.reads.get() + 1);
        if Some(target) == self.current_edge() && comp == CompTypeId(9) && field == "x" {
            Ok(Value::Int(22))
        } else {
            Err(KernelError::new(ErrorCode::NotFound, "unavailable"))
        }
    }
}

pub fn plan(ops: Vec<ExprOp>) -> ExprPlan {
    ExprPlan {
        max_ops: ops.len() as u32,
        ops,
        fields: vec!["y".into(), "x".into()],
    }
}

pub fn run(ops: Vec<ExprOp>) -> Result<Value, KernelError> {
    ScalarVm::eval(
        &plan(ops),
        &Context::default(),
        &mut BudgetMeter::new(Default::default()),
    )
}
