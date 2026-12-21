use super::*;

#[derive(Clone, Debug, Eq)]
pub(super) struct EnumType {
    pub(super) name: String,
    source: bool,
}

// An upgrade can change membership without changing nominal identity.
impl PartialEq for EnumType {
    fn eq(&self, other: &Self) -> bool {
        self.name == other.name
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) enum Ty {
    // Only during target-only validation of a migration. Executable plans
    // are compiled again with the actual source fields bound.
    UnboundOld,
    Null,
    Bool,
    Int,
    Float,
    Decimal,
    Rational,
    Str,
    Enum(Arc<EnumType>),
    Record(String),
    // Preserve possible literal values across choose/coalesce until the
    // surrounding expression supplies a nominal enum type.
    Literals(Arc<BTreeSet<String>>),
    // At least one branch used `.member`. Unlike quoted literals these
    // values must acquire an enum type, even if every branch spells a string.
    EnumSymbols(Arc<BTreeSet<String>>),
    Ref(TargetKind),
    Optional(Box<Ty>),
    List(Box<Ty>),
    Map(Box<Ty>),
}

impl Ty {
    pub fn parse(s: &str) -> Check<Self> {
        use Ty::*;
        let wrapped = |prefix| s.strip_prefix(prefix).and_then(|r| r.strip_suffix(')'));
        Ok(match s {
            "int" => Int,
            "float" => Float,
            "bool" => Bool,
            "str" => Str,
            "decimal" => Decimal,
            "rational" => Rational,
            "ref(node)" => Ref(TargetKind::Node),
            "ref(edge)" => Ref(TargetKind::Edge),
            "ref" | "ref(any)" => Ref(TargetKind::Any),
            _ if s.len() <= 128 => {
                if let Some(inner) = wrapped("optional(") {
                    let ty = Self::parse(inner)?;
                    if matches!(ty, Optional(_)) {
                        return Err(invalid("nested optional"));
                    }
                    Optional(Box::new(ty))
                } else if let Some(inner) = wrapped("list(") {
                    List(Box::new(Self::parse(inner)?))
                } else if let Some(inner) = wrapped("map(str,") {
                    Map(Box::new(Self::parse(inner)?))
                } else if let Some(name) = wrapped("record(") {
                    Record(name.to_owned())
                } else if s.contains('.') && s.split('.').all(ident) {
                    // All source names have already been bound by enums::bind.
                    Enum(Arc::new(EnumType {
                        name: s.into(),
                        source: false,
                    }))
                } else {
                    return Err(invalid(format!("unknown type {s}")));
                }
            }
            _ => return Err(invalid("type too long")),
        })
    }

    pub fn numeric(&self) -> bool {
        matches!(
            self,
            Self::Int | Self::Float | Self::Decimal | Self::Rational
        )
    }

    pub fn mark_source(&mut self) {
        match self {
            Self::Enum(ty) => Arc::make_mut(ty).source = true,
            Self::Optional(inner) | Self::List(inner) | Self::Map(inner) => inner.mark_source(),
            _ => {}
        }
    }

    pub fn source_enum(&self) -> bool {
        match self {
            Self::Enum(ty) => ty.source,
            Self::Optional(inner) | Self::List(inner) | Self::Map(inner) => inner.source_enum(),
            _ => false,
        }
    }

    pub fn contains_ref(&self) -> bool {
        match self {
            // 值内部也可能含引用；索引过滤器不得绕过引用可见性限制。
            Self::Ref(_) | Self::Record(_) => true,
            Self::Optional(inner) | Self::List(inner) | Self::Map(inner) => inner.contains_ref(),
            _ => false,
        }
    }

    pub fn required(&self) -> &Self {
        if let Self::Optional(inner) = self {
            inner
        } else {
            self
        }
    }

    pub fn accepts(&self, actual: &Self, enums: &EnumTable) -> bool {
        self == actual
            || match self {
                Self::Optional(inner) => {
                    *actual == Self::Null || inner.accepts(actual.required(), enums)
                }
                Self::Str => matches!(actual, Self::Literals(_)),
                Self::Enum(ty) => {
                    matches!(actual, Self::Literals(values) | Self::EnumSymbols(values)
                        if enums.get(&ty.name).is_some_and(|spec| values.is_subset(&spec.values)))
                }
                Self::Ref(TargetKind::Any) => matches!(actual, Self::Ref(_)),
                _ => false,
            }
    }

    pub fn expect(&self, actual: &Self) -> Check<()> {
        self.expect_in(actual, &EnumTable::new())
    }

    pub fn expect_in(&self, actual: &Self, enums: &EnumTable) -> Check<()> {
        if self.accepts(actual, enums) || *actual == Self::UnboundOld {
            Ok(())
        } else {
            Err(error(
                ErrorCode::CompileError,
                format!("expected {self:?}, got {actual:?}"),
            ))
        }
    }
}

pub(super) fn member_type(plan: &CompiledPackSet, ty: &Ty, key: &str) -> Check<Ty> {
    let Ty::Record(name) = ty else {
        return Err(invalid(format!(
            "field {key} requires a non-null value component, got {ty:?}"
        )));
    };
    let field = plan
        .value_types
        .get(name)
        .and_then(|spec| spec.fields.get(key))
        .ok_or_else(|| invalid(format!("undeclared field {name}.{key}")))?;
    Ty::parse(&field.ty)
}

pub(super) fn field_type(comp: &CompiledCompSchema, field: &str) -> Check<Ty> {
    Ty::parse(
        &comp
            .fields
            .get(field)
            .ok_or_else(|| invalid(format!("undeclared field {field}")))?
            .ty,
    )
}

pub(super) fn validate_field(field: &FieldSchema, enums: &EnumTable) -> Check<()> {
    fn members(ty: &Ty, value: &Value, enums: &EnumTable) -> bool {
        match (ty.required(), value) {
            (Ty::Enum(ty), Value::Str(v)) => enums
                .get(&ty.name)
                .is_some_and(|spec| spec.values.contains(v)),
            (Ty::List(inner), Value::List(items)) => items.iter().all(|v| members(inner, v, enums)),
            (Ty::Map(inner), Value::Map(items)) => items.values().all(|v| members(inner, v, enums)),
            _ => true,
        }
    }
    let ty = Ty::parse(&field.ty)?;
    if (field.min.is_some() || field.max.is_some()) && !ty.required().numeric()
        || matches!((field.min, field.max), (Some(a), Some(b)) if a > b)
    {
        return Err(invalid("invalid field bounds"));
    }
    if field
        .default_literal()?
        .is_some_and(|value| !field.in_bounds(&value) || !members(&ty, &value, enums))
    {
        return Err(invalid(format!("invalid default for {ty:?}")));
    }
    Ok(())
}

fn fields(
    doc: &BlueprintDoc,
    path: &str,
    fields: &BTreeMap<String, FieldSchema>,
    enums: &EnumTable,
) -> Check<()> {
    for (name, field) in fields {
        let key = format!("{path}.fields.{name}");
        if !ident(name) {
            return Err(at(invalid("invalid field name"), doc, &key));
        }
        validate_field(field, enums).map_err(|e| at(e, doc, &key))?;
    }
    Ok(())
}

// A single overflowing OR operand moves the whole group into the guard. AND
// operands can still be tested individually. Primary buckets use full IDs.
#[derive(PartialEq, Eq, PartialOrd, Ord)]
enum Priority {
    RequiredAny,
    RequiredAll,
    Edge,
    Any,
    Node,
}

pub(super) fn layout(
    packs: &Packages,
    inherited: &BTreeMap<String, CompTypeId>,
) -> Check<BTreeMap<String, CompTypeId>> {
    let filters = access::validate(packs)?;
    let mut occupied = BTreeSet::new();
    let mut layout = BTreeMap::new();
    let mut pending = BTreeSet::new();
    for &doc in &packs.order {
        for (name, spec) in &doc.components {
            let full = format!("{}.{name}", doc.pack.id);
            if let Some(&id) = inherited.get(&full) {
                if !occupied.insert(id.0)
                    || (id.0 < CompBitset::BITS && spec.target == TargetKind::Node)
                {
                    return Err(at(
                        invalid(format!(
                            "invalid or duplicate inherited ID {} for {full}",
                            id.0
                        )),
                        doc,
                        &format!("components.{name}"),
                    ));
                }
                layout.insert(full, id);
                continue;
            }
            let priority = match spec.target {
                TargetKind::Node => Priority::Node,
                _ if filters.any.contains(&full) => Priority::RequiredAny,
                _ if filters.all.contains(&full) => Priority::RequiredAll,
                TargetKind::Edge => Priority::Edge,
                TargetKind::Any => Priority::Any,
            };
            pending.insert((priority, full));
        }
    }
    if let Some(name) = inherited.keys().find(|name| !layout.contains_key(*name)) {
        return Err(invalid(format!("missing inherited component {name}")));
    }
    // Walk holes in ascending order. Even a locked u32::MAX must leave lower
    // vacancies usable. Only nodes force the cursor past the mask range.
    let mut next = 0u64;
    for (priority, full) in pending {
        if priority == Priority::Node {
            next = next.max(u64::from(CompBitset::BITS));
        }
        loop {
            let id = u32::try_from(next).map_err(|_| invalid("too many components"))?;
            next += 1;
            if !occupied.contains(&id) {
                layout.insert(full, CompTypeId(id));
                break;
            }
        }
    }
    Ok(layout)
}

pub(super) fn validate(packs: &Packages, plan: &mut CompiledPackSet) -> Check<()> {
    let mut components = BTreeMap::new();
    // 必填单值边才需要证明可构造性。记录要求所有依赖可终止，联合只需一条分支可终止。
    // 反向传播避免递归展开，也允许 Tree = Leaf | Branch、Branch.child: Tree。
    let mut required = BTreeMap::new();
    let mut parents: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
    for (name, spec) in &plan.value_types {
        let (owner, path) = name.rsplit_once('.').unwrap();
        fields(
            packs.docs[owner],
            &format!("value_types.{path}"),
            &spec.fields,
            &plan.enums,
        )?;
        let mut next = BTreeSet::new();
        for field in spec.fields.values() {
            if let Some(target) = field
                .ty
                .strip_prefix("record(")
                .and_then(|s| s.strip_suffix(')'))
            {
                next.insert(target);
            }
        }
        required.insert(name.as_str(), next.len());
        for target in next {
            parents.entry(target).or_default().push(name);
        }
    }
    for (name, branches) in &plan.value_unions {
        required.insert(name.as_str(), 1);
        for target in branches.values() {
            parents.entry(target).or_default().push(name);
        }
    }
    let mut ready: Vec<_> = required
        .iter()
        .filter_map(|(&name, &n)| (n == 0).then_some(name))
        .collect();
    while let Some(name) = ready.pop() {
        for &parent in parents.get(name).into_iter().flatten() {
            let count = required.get_mut(parent).unwrap();
            if *count != 0 {
                *count -= 1;
                if *count == 0 {
                    ready.push(parent);
                }
            }
        }
    }
    if let Some((&from, _)) = required.iter().find(|(_, count)| **count != 0) {
        let (owner, path) = from.rsplit_once('.').unwrap();
        let section = if plan.value_unions.contains_key(from) {
            "value_unions"
        } else {
            "value_types"
        };
        return Err(at(
            error(
                ErrorCode::CycleDetected,
                format!("required value cycle: {from} has no finite construction"),
            ),
            packs.docs[owner],
            &format!("{section}.{path}"),
        ));
    }
    for &doc in &packs.order {
        for (path, names) in [
            ("components", doc.components.keys().collect::<Vec<_>>()),
            ("capabilities", doc.capabilities.keys().collect()),
            ("predicates", doc.predicates.keys().collect()),
            ("indexes", doc.indexes.keys().collect()),
            ("search_indexes", doc.search_indexes.keys().collect()),
            ("scope_facets", doc.scope_facets.keys().collect()),
            ("occurrences", doc.occurrences.keys().collect()),
            ("extension_points", doc.extension_points.keys().collect()),
            ("actions", doc.actions.keys().collect()),
            ("queries", doc.queries.keys().collect()),
            ("views", doc.views.keys().collect()),
        ] {
            for name in names {
                if !ident(name) {
                    return Err(at(
                        invalid("invalid declaration name"),
                        doc,
                        &format!("{path}.{name}"),
                    ));
                }
            }
        }
        for (name, native) in &doc.natives {
            if native.resolve(&doc.pack, name).is_none()
                || doc.predicates.contains_key(name)
                || doc.capabilities.contains_key(name)
            {
                return Err(at(
                    invalid(format!(
                        "unregistered or conflicting native signature: {name}"
                    )),
                    doc,
                    &format!("natives.{name}"),
                ));
            }
        }
        for (name, facet) in &doc.scope_facets {
            fields(
                doc,
                &format!("scope_facets.{name}"),
                &facet.fields,
                &plan.enums,
            )?;
        }
        for (name, spec) in &doc.components {
            let path = format!("components.{name}");
            fields(doc, &path, &spec.fields, &plan.enums)?;
            if spec.target == TargetKind::Node && spec.edge_index {
                return Err(at(
                    invalid("node component cannot have an edge index"),
                    doc,
                    &format!("{path}.edge_index"),
                ));
            }
            let full = format!("{}.{name}", doc.pack.id);
            components.insert(plan.comp_by_name[&full], (doc, path, spec));
        }
    }
    let mut edges = BTreeMap::new();
    for (&id, (doc, path, spec)) in &components {
        let mut requires = vec![];
        let mut seen = BTreeSet::new();
        for (j, name) in spec.requires.iter().enumerate() {
            let locate = |e| at(e, doc, &format!("{path}.requires.{j}"));
            let dep = plan.comp_by_name[&packs.component(doc, name).map_err(locate)?];
            let other = components[&dep].2;
            if !seen.insert(dep)
                || !Ty::Ref(other.target).accepts(&Ty::Ref(spec.target), &plan.enums)
                || (!spec.ephemeral && other.ephemeral)
            {
                return Err(locate(invalid(format!(
                    "incompatible or duplicate prerequisite {name}"
                ))));
            }
            requires.push(dep);
        }
        edges.insert(id, seen);
        plan.comp_schemas.insert(
            id,
            CompiledCompSchema {
                target: spec.target,
                ephemeral: spec.ephemeral,
                edge_index: spec.edge_index,
                role: spec.role,
                fields: spec.fields.clone(),
                requires,
            },
        );
    }
    dag::topo(&edges).map_err(|(from, to)| {
        let (doc, path, _) = &components[&from];
        let j = plan.comp_schemas[&from]
            .requires
            .iter()
            .position(|id| *id == to)
            .unwrap();
        at(
            error(ErrorCode::CycleDetected, "cyclic component prerequisites"),
            doc,
            &format!("{path}.requires.{j}"),
        )
    })?;
    Ok(())
}
