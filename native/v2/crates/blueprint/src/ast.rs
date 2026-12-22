use super::*;
pub type ExprAst = String;
pub type CompRef = String;
pub type Params = BTreeMap<String, String>;
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PackHeader {
    pub id: String,
    pub version: u32,
}
pub type PackRef = PackHeader;
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TargetKind {
    Node,
    Edge,
    Any,
}
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ComponentRole {
    #[default]
    Primary,
    Auxiliary,
}
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FieldSchema {
    #[serde(rename = "type")]
    pub ty: String,
    pub min: Option<i64>,
    pub max: Option<i64>,
    #[serde(
        default,
        deserialize_with = "crate::wire::default_value",
        skip_serializing_if = "Option::is_none"
    )]
    pub default: Option<serde_json::Value>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ComponentSchema {
    pub target: TargetKind,
    #[serde(default)]
    pub ephemeral: bool,
    #[serde(default)]
    pub edge_index: bool,
    #[serde(default)]
    pub role: ComponentRole,
    #[serde(default)]
    pub fields: BTreeMap<String, FieldSchema>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub checks: BTreeMap<String, ExprAst>,
    #[serde(default)]
    pub requires: Vec<CompRef>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IndexSpec {
    #[serde(skip)]
    pub name: String,
    #[serde(rename = "target")]
    pub target_component: CompRef,
    #[serde(rename = "where")]
    pub filter_expr: Option<ExprAst>,
    pub order_by: Vec<String>,
}
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AnalyzerKind {
    CjkNgram,
    TokenBm25,
    FuzzyTrigram,
}
fn yes() -> bool {
    true
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SearchIndexSpec {
    #[serde(skip)]
    pub name: String,
    #[serde(rename = "target")]
    pub target_component: CompRef,
    pub fields: Vec<String>,
    pub analyzers: Vec<AnalyzerKind>,
    #[serde(default = "yes")]
    pub scope_partitioned: bool,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Predicate {
    #[serde(default)]
    pub params: Params,
    pub expr: ExprAst,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ValueSchema {
    #[serde(deserialize_with = "crate::wire::unique_map")]
    pub fields: BTreeMap<String, FieldSchema>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub checks: BTreeMap<String, ExprAst>,
}
/// 开放值模板只包含已解析的模式，参数只在类型位置参与替换。
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ValueTemplate {
    pub parameters: Vec<String>,
    #[serde(default, skip_serializing_if = "std::collections::BTreeSet::is_empty")]
    pub numeric: std::collections::BTreeSet<String>,
    pub body: ValueSchema,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub locals: BTreeMap<String, ValueSchema>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ValueApplication {
    pub template: String,
    pub arguments: Vec<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScopeFacet {
    pub privileged: bool,
    pub fields: BTreeMap<String, FieldSchema>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ExtensionPoint {
    pub params: Params,
    pub returns: String,
    pub reducer: String,
    #[serde(default)]
    pub hooks: BTreeMap<String, ExprAst>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Occurrence {
    pub fields: Params,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Migration {
    pub id: String,
    pub from: u32,
    pub to: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub from_doc_id: Option<String>,
    #[serde(default, deserialize_with = "crate::wire::unique_map")]
    pub params: BTreeMap<String, FieldSchema>,
    pub steps: Vec<MigrationStep>,
    #[serde(default)]
    pub assertions: Vec<MigrationAssertion>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum MigrationStep {
    TransformComponent {
        component: CompRef,
        #[serde(deserialize_with = "crate::wire::unique_map")]
        fields: BTreeMap<String, ExprAst>,
    },
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct MigrationAssertion {
    pub component: CompRef,
    pub expr: ExprAst,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Installation {
    #[serde(default, deserialize_with = "crate::wire::unique_map")]
    pub params: BTreeMap<String, FieldSchema>,
    pub steps: Vec<InstallationStep>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum InstallationStep {
    AttachComponent {
        target: TargetKind,
        select: ExprAst,
        component: CompRef,
        #[serde(default, deserialize_with = "crate::wire::unique_map")]
        fields: BTreeMap<String, ExprAst>,
    },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EnumSpec {
    #[serde(default)]
    pub open: bool,
    pub values: Vec<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EnumExtension {
    pub values: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FocusVarSpec {
    #[serde(rename = "type")]
    pub ty: String,
    #[serde(
        default,
        deserialize_with = "crate::wire::default_value",
        skip_serializing_if = "Option::is_none"
    )]
    pub default: Option<serde_json::Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub from_query: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields, bound(deserialize = "E: Deserialize<'de>"))]
pub struct LensSpec<E = ExprAst> {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub summary: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<E>,
    pub views: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields, bound(deserialize = "E: Deserialize<'de>"))]
pub struct NoteSpec<E = ExprAst> {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<E>,
    pub text: String,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ComponentGuide {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub summary: Option<String>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub fields: BTreeMap<String, String>,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields, bound(deserialize = "E: Deserialize<'de>"))]
pub struct PackGuide<E = ExprAst> {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub role: Option<String>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub focus: BTreeMap<String, FocusVarSpec>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub rules: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub entry: Vec<String>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub lenses: BTreeMap<String, LensSpec<E>>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub components: BTreeMap<CompRef, ComponentGuide>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub notes: Vec<NoteSpec<E>>,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields, bound(deserialize = "E: Deserialize<'de>"))]
pub struct ActionGuide<E = ExprAst> {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub alias: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub summary: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<E>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when_blocked: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub after: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub confirm: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lens: Option<String>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub bind: BTreeMap<String, String>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub params: BTreeMap<String, String>,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields, bound(deserialize = "E: Deserialize<'de>"))]
pub struct ViewGuide<E = ExprAst> {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub alias: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub summary: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub when: Option<E>,
    #[serde(default)]
    pub hide_empty: bool,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub bind: BTreeMap<String, String>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub params: BTreeMap<String, String>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub fields: BTreeMap<String, String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BlueprintDoc {
    #[serde(deserialize_with = "crate::wire::format")]
    pub format: String,
    pub pack: PackHeader,
    #[serde(default)]
    pub requires: Vec<PackRef>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub enums: BTreeMap<String, EnumSpec>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub extend_enums: BTreeMap<String, EnumExtension>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub value_types: BTreeMap<String, ValueSchema>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub value_templates: BTreeMap<String, ValueTemplate>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub value_applications: BTreeMap<String, ValueApplication>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unions",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub value_unions: BTreeMap<String, BTreeMap<String, String>>,
    #[serde(default)]
    pub components: BTreeMap<String, ComponentSchema>,
    #[serde(default)]
    pub capabilities: BTreeMap<String, Predicate>,
    #[serde(default)]
    pub scope_facets: BTreeMap<String, ScopeFacet>,
    #[serde(default, deserialize_with = "crate::wire::indexes")]
    pub indexes: BTreeMap<String, IndexSpec>,
    #[serde(default, deserialize_with = "crate::wire::search_indexes")]
    pub search_indexes: BTreeMap<String, SearchIndexSpec>,
    #[serde(default)]
    pub extension_points: BTreeMap<String, ExtensionPoint>,
    #[serde(default)]
    pub occurrences: BTreeMap<String, Occurrence>,
    #[serde(default)]
    pub predicates: BTreeMap<String, Predicate>,
    #[serde(default)]
    pub actions: BTreeMap<String, ActionSpec>,
    #[serde(default)]
    pub reactions: Vec<ReactionRule>,
    #[serde(default)]
    pub queries: BTreeMap<String, QuerySpec>,
    #[serde(default)]
    pub views: BTreeMap<String, ViewSpec>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub migrations: Vec<Migration>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub installation: Option<Installation>,
    #[serde(
        default,
        deserialize_with = "crate::wire::unique_map",
        skip_serializing_if = "BTreeMap::is_empty"
    )]
    pub natives: BTreeMap<String, NativeSignature>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub guide: Option<PackGuide>,
    #[serde(skip)]
    pub(crate) spans: BTreeMap<String, (u32, u32)>,
}
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FilterAst {
    pub primary_comp: Option<CompRef>,
    #[serde(default)]
    pub required_all: Vec<CompRef>,
    #[serde(default)]
    pub required_any: Vec<CompRef>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
pub enum GraphAst {
    Neighbors {
        direction: Direction,
        #[serde(default)]
        edge_filter: FilterAst,
        edge_guard: Option<ExprAst>,
        node_filter: Option<ExprAst>,
        limit: u32,
    },
    Aggregate {
        direction: Direction,
        #[serde(default)]
        edge_filter: FilterAst,
        edge_guard: Option<ExprAst>,
        value_expr: ExprAst,
        reducer: AggregateKind,
        limit: u32,
    },
    ShortestPath {
        direction: Direction,
        #[serde(default)]
        edge_filter: FilterAst,
        edge_guard: Option<ExprAst>,
        cost_expr: ExprAst,
        target_filter: Option<ExprAst>,
        max_cost: Option<Value>,
        #[serde(default)]
        budget: BudgetLimit,
    },
    Propagate {
        direction: Direction,
        #[serde(default)]
        edge_filter: FilterAst,
        edge_guard: Option<ExprAst>,
        hop_step: ExprAst,
        threshold: Value,
        merge: PropagateMerge,
        cycle: CyclePolicy,
        #[serde(default)]
        budget: BudgetLimit,
    },
    Traverse {
        direction: Direction,
        #[serde(default)]
        edge_filter: FilterAst,
        edge_guard: Option<ExprAst>,
        node_filter: Option<ExprAst>,
        overlay_ref_comp: Option<(CompRef, String)>,
        max_depth: u32,
        #[serde(default)]
        budget: BudgetLimit,
    },
}
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BarrierKind {
    Ready,
    MustComplete,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(
    tag = "op",
    rename_all = "snake_case",
    deny_unknown_fields,
    bound(deserialize = "E: Deserialize<'de>, C: Ord + Deserialize<'de>, G: Deserialize<'de>")
)]
pub enum ActionStmt<E = ExprAst, C = CompRef, G = GraphAst> {
    Guard {
        expr: E,
    },
    Require {
        expr: E,
        reason: String,
    },
    Let {
        name: String,
        value: E,
    },
    Claim {
        target: E,
        path: Vec<String>,
    },
    CreateNode {
        id: E,
        bind: Option<String>,
        #[serde(default, deserialize_with = "crate::wire::action_components")]
        components: BTreeMap<C, BTreeMap<String, E>>,
    },
    CreateEdge {
        id: E,
        bind: Option<String>,
        from: E,
        to: E,
        #[serde(deserialize_with = "crate::wire::action_components")]
        components: BTreeMap<C, BTreeMap<String, E>>,
    },
    DeleteNode {
        target: E,
    },
    DeleteEdge {
        target: E,
    },
    Transfer {
        from: E,
        to: E,
        component: C,
        field: String,
        amount: E,
    },
    Patch {
        target: E,
        component: C,
        fields: BTreeMap<String, E>,
    },
    SetField {
        target: E,
        component: C,
        field: String,
        value: E,
    },
    Emit {
        occurrence: String,
        fields: BTreeMap<String, E>,
    },
    StepLoop {
        index: String,
        clock: E,
        target: E,
        component: C,
        field: String,
        max_steps: Option<u32>,
        hook: Option<String>,
        body: Vec<Self>,
    },
    YieldBoundary,
    ForEach {
        seed: E,
        graph: G,
        limit: u32,
        body: Vec<Self>,
    },
    ForEachEdge {
        seed: E,
        direction: Direction,
        component: C,
        bind: String,
        scan: u32,
        limit: u32,
        body: Vec<Self>,
    },
    ReduceHooks {
        hook: String,
        args: BTreeMap<String, E>,
        reducer: String,
    },
    Deliver {
        channel: String,
        fields: BTreeMap<String, E>,
    },
    Bridge {
        bridge: String,
        fields: BTreeMap<String, E>,
    },
    Barrier {
        kind: BarrierKind,
        reason: String,
        fields: BTreeMap<String, E>,
    },
    /// Bind one uniform integer in the inclusive range, in execution order.
    Random {
        name: String,
        low: E,
        high: E,
    },
    /// Evaluate one zero-based arm index, then run that block in a child scope.
    Match {
        selector: E,
        arms: Vec<Vec<Self>>,
    },
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(
    deny_unknown_fields,
    bound(deserialize = "E: Deserialize<'de>, C: Ord + Deserialize<'de>, G: Deserialize<'de>")
)]
pub struct ActionSpec<E = ExprAst, C = CompRef, G = GraphAst> {
    #[serde(default)]
    pub params: Params,
    pub required_perm: ActionPerm,
    #[serde(default)]
    pub guards: Vec<E>,
    pub body: Vec<ActionStmt<E, C, G>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub guide: Option<ActionGuide<E>>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(
    deny_unknown_fields,
    bound(deserialize = "E: Deserialize<'de>, C: Ord + Deserialize<'de>, G: Deserialize<'de>")
)]
pub struct ReactionRule<E = ExprAst, C = CompRef, G = GraphAst> {
    pub on: String,
    #[serde(rename = "where")]
    pub filter_expr: Option<E>,
    pub body: Vec<ActionStmt<E, C, G>>,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(
    tag = "op",
    rename_all = "snake_case",
    deny_unknown_fields,
    bound(deserialize = "E: Deserialize<'de>, G: Deserialize<'de>")
)]
pub enum QueryStmt<E = ExprAst, G = GraphAst> {
    IndexMin {
        index: String,
        #[serde(default)]
        prefix: Vec<E>,
        gt: Option<E>,
        lte: Option<E>,
    },
    IndexRange {
        index: String,
        #[serde(default)]
        prefix: Vec<E>,
        gt: Option<E>,
        lte: Option<E>,
        limit: u32,
    },
    TextSearch {
        index: String,
        query: E,
        limit: u32,
    },
    SemanticSearch {
        index: String,
        query: E,
        limit: u32,
    },
    GraphOp {
        seed: Option<E>,
        graph: G,
    },
    ExpandOverlay {
        evidence_ref: E,
        #[serde(default)]
        required_comps: Vec<String>,
    },
    Project {
        #[serde(rename = "where")]
        filter_expr: Option<E>,
        fields: BTreeMap<String, E>,
    },
}
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(
    deny_unknown_fields,
    bound(deserialize = "E: Deserialize<'de>, G: Deserialize<'de>")
)]
pub struct QuerySpec<E = ExprAst, G = GraphAst> {
    #[serde(default)]
    pub params: Params,
    pub body: Vec<QueryStmt<E, G>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub guide: Option<ViewGuide<E>>,
}
pub type ViewSpec<E = ExprAst, G = GraphAst> = QuerySpec<E, G>;
