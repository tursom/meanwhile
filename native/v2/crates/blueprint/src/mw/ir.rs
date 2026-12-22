//! Intermediate representation of MW declarations, before member resolution.
use super::Span;
use serde_json::Value;
use std::collections::BTreeMap;

pub(super) struct Parsed {
    // Header (format, pack, requires) only.
    pub header: Value,
    pub locations: BTreeMap<String, Span>,
    pub declarations: Vec<Declaration>,
    pub members: Vec<Member>,
}

pub(super) struct Declaration {
    pub section: String,
    pub name: String, // decimal index for reactions
    pub spec: Object,
}

pub(super) struct Member {
    pub span: Span,
    pub kind: String,
    pub component: String,
    pub name: String,                  // short (unqualified) name
    pub params: Vec<(String, String)>, // preserve declaration order
    pub spec: Object,
}

pub(super) type Object = BTreeMap<String, Node>;
pub(super) type Body = Vec<(Span, Object)>;
pub(super) enum Node {
    Json(Value),
    Expr(Expr),
    Object(Object),
    Components(Vec<(Span, String, Node)>),
    List(Vec<Node>),
    Body(Body),
    Arms(Vec<(Expr, Body)>),
}

// Both match forms use `pattern` (empty for `_`) or `variant` (key, one
// binder child) for value tests; condition tests are ordinary expressions.
// A `collect` names the reduction and holds [source, filter, projection].
// The source kind is nodes/out/in/both; it names the component and holds
// the seed. Only the filter and projection can contain bound `item` leaves.
pub(super) struct Expr {
    pub span: Span,
    pub kind: &'static str,
    pub name: String,
    pub args: Vec<Expr>,
}

impl Expr {
    pub fn binder(&self) -> Option<&str> {
        (self.kind == "variant").then(|| self.args[0].name.as_str())
    }
}
