use super::*;

pub type ExprPlanId = u32;
pub type GraphSpecId = u32;
pub type FieldIdx = u16;
pub type SmallArgs = Vec<Reg>;
#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub struct Reg(pub u8);
#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub enum SlotRef {
    Param(u16),
    SelfEntity,
    CurrentNode,
    CurrentEdge,
    Accumulator,
    EventField(u16),
    Local(u8),
    CollectionItem,
}
#[derive(Clone, Copy, Debug, Serialize, Deserialize)]
pub enum PureBuiltin {
    Clamp,
    MinNonNull,
    MaxNonNull,
    Abs,
    Coalesce,
    Len,
    Contains,
    StartsWith,
    MergeRankRrf,
    Math(MathFn),
    Concat,
    ToStr,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub enum ExprOp {
    LoadConst(Reg, Value),
    LoadSlot(Reg, SlotRef),
    HasComp(Reg, Reg, CompTypeId),
    GetField(Reg, Reg, CompTypeId, FieldIdx),
    Add(Reg, Reg, Reg),
    Sub(Reg, Reg, Reg),
    Mul(Reg, Reg, Reg),
    Div(Reg, Reg, Reg),
    Mod(Reg, Reg, Reg),
    Neg(Reg, Reg, Reg),
    Eq(Reg, Reg, Reg),
    Ne(Reg, Reg, Reg),
    Lt(Reg, Reg, Reg),
    Le(Reg, Reg, Reg),
    Gt(Reg, Reg, Reg),
    Ge(Reg, Reg, Reg),
    Not(Reg, Reg),
    JumpIfFalse(Reg, u16),
    JumpIfTrue(Reg, u16),
    Jump(u16),
    CallBuiltin(Reg, PureBuiltin, SmallArgs),
    Return(Reg),
    EdgeSource(Reg, Reg),
    EdgeTarget(Reg, Reg),
    /// (result, source, target, indexed component, resume PC). The intervening
    /// instructions are a boolean filter ending in Return, run per matching edge.
    EdgeExists(Reg, Reg, Reg, CompTypeId, u16),
    /// Filter and projection are separate forward blocks ending in Return.
    /// A relation seed is captured before either block reuses the output register.
    Collect {
        dst: Reg,
        source: Option<(Reg, Direction)>,
        component: CompTypeId,
        reducer: AggregateKind,
        initial: Value,
        project: u16,
        resume: u16,
    },
    /// Paired, comparison-only instructions. Resolve both operands in the
    /// same snapshot dictionary; never return a physical code to a caller.
    GetEnumField(Reg, Reg, CompTypeId, FieldIdx),
    EnumLiteral(Reg, CompTypeId, FieldIdx, String),
    MakeRecord(Reg, Vec<(String, Reg)>),
    MakeList(Reg, SmallArgs),
    Member(Reg, Reg, String),
    MapGet(Reg, Reg, Reg),
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ExprPlan {
    pub ops: Vec<ExprOp>,
    pub max_ops: u32,
    pub fields: Vec<String>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EdgeFilter {
    pub primary_comp: Option<CompTypeId>,
    pub required_all: CompBitset,
    pub required_any: Option<CompBitset>,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AggregateKind {
    Sum,
    Min,
    Max,
    Count,
    Any,
    All,
    Exists,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PropagateMerge {
    MaxStrength,
    MinCost,
    MultiLabel,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CyclePolicy {
    NoRevisitNode,
    NoRevisitEdge,
    AllowBounded,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum GraphOpSpec {
    Neighbors {
        direction: Direction,
        edge_filter: EdgeFilter,
        edge_guard: Option<ExprPlanId>,
        node_filter: Option<ExprPlanId>,
        limit: u32,
    },
    Aggregate {
        direction: Direction,
        edge_filter: EdgeFilter,
        edge_guard: Option<ExprPlanId>,
        value_expr: ExprPlanId,
        reducer: AggregateKind,
        limit: u32,
    },
    ShortestPath {
        direction: Direction,
        edge_filter: EdgeFilter,
        edge_guard: Option<ExprPlanId>,
        cost_expr: ExprPlanId,
        target_filter: Option<ExprPlanId>,
        max_cost: Option<Value>,
        budget: BudgetLimit,
    },
    Propagate {
        direction: Direction,
        edge_filter: EdgeFilter,
        edge_guard: Option<ExprPlanId>,
        hop_step: ExprPlanId,
        threshold: Value,
        merge: PropagateMerge,
        cycle: CyclePolicy,
        budget: BudgetLimit,
    },
    Traverse {
        direction: Direction,
        edge_filter: EdgeFilter,
        edge_guard: Option<ExprPlanId>,
        node_filter: Option<ExprPlanId>,
        overlay_ref_comp: Option<(CompTypeId, String)>,
        max_depth: u32,
        budget: BudgetLimit,
    },
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CompiledCompSchema {
    pub target: TargetKind,
    pub ephemeral: bool,
    pub edge_index: bool,
    pub role: ComponentRole,
    pub fields: BTreeMap<String, FieldSchema>,
    pub requires: Vec<CompTypeId>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CompiledIndexSpec {
    pub target_component: CompTypeId,
    pub filter_expr: Option<ExprPlanId>,
    pub order_by: Vec<String>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CompiledSearchSpec {
    pub target_component: CompTypeId,
    pub fields: Vec<String>,
    pub analyzers: Vec<AnalyzerKind>,
    pub scope_partitioned: bool,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct HookImpl {
    pub pack_id: String,
    pub hook_name: String,
    pub expr: ExprPlanId,
}

pub type ActionPlan = ActionSpec<ExprPlanId, CompTypeId, GraphSpecId>;
pub type ReactionPlan = ReactionRule<ExprPlanId, CompTypeId, GraphSpecId>;
pub type QueryPlan = QuerySpec<ExprPlanId, GraphSpecId>;
pub type ViewPlan = ViewSpec<ExprPlanId, GraphSpecId>;
pub type EnumTable = BTreeMap<String, CompiledEnum>;

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CompiledEnum {
    pub open: bool,
    pub values: std::collections::BTreeSet<String>,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CompiledGuide {
    pub packs: BTreeMap<String, PackGuide<ExprPlanId>>,
    /// The slot layout used by every guide condition, across all packages.
    pub focus_order: Vec<String>,
    pub focus: BTreeMap<String, FocusVarSpec>,
    pub action_aliases: BTreeMap<String, String>,
    pub query_aliases: BTreeMap<String, String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct CompiledPackSet {
    pub pack_digest: Hash32,
    pub pack_order: Vec<(String, u32)>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub enums: EnumTable,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub value_types: BTreeMap<String, ValueSchema>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub value_unions: BTreeMap<String, BTreeMap<String, String>>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub component_checks: BTreeMap<CompTypeId, BTreeMap<String, ExprPlanId>>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub value_checks: BTreeMap<String, BTreeMap<String, ExprPlanId>>,
    pub comp_by_name: BTreeMap<String, CompTypeId>,
    pub comp_schemas: BTreeMap<CompTypeId, CompiledCompSchema>,
    pub expr_plans: Vec<ExprPlan>,
    pub graph_specs: Vec<GraphOpSpec>,
    pub indexes: BTreeMap<String, CompiledIndexSpec>,
    pub search_indexes: BTreeMap<String, CompiledSearchSpec>,
    pub extension_hooks: BTreeMap<String, Vec<HookImpl>>,
    pub actions: BTreeMap<String, ActionPlan>,
    pub reactions_by_occ: BTreeMap<String, Vec<ReactionPlan>>,
    pub queries: BTreeMap<String, QueryPlan>,
    pub views: BTreeMap<String, ViewPlan>,
    pub source_map: BTreeMap<u32, SourceSpan>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub guide: Option<CompiledGuide>,
}
impl Default for CompiledPackSet {
    fn default() -> Self {
        Self {
            pack_digest: Hash32([0; 32]),
            pack_order: vec![],
            enums: EnumTable::new(),
            value_types: BTreeMap::new(),
            value_unions: BTreeMap::new(),
            component_checks: BTreeMap::new(),
            value_checks: BTreeMap::new(),
            comp_by_name: BTreeMap::new(),
            comp_schemas: BTreeMap::new(),
            expr_plans: vec![],
            graph_specs: vec![],
            indexes: BTreeMap::new(),
            search_indexes: BTreeMap::new(),
            extension_hooks: BTreeMap::new(),
            actions: BTreeMap::new(),
            reactions_by_occ: BTreeMap::new(),
            queries: BTreeMap::new(),
            views: BTreeMap::new(),
            source_map: BTreeMap::new(),
            guide: None,
        }
    }
}
