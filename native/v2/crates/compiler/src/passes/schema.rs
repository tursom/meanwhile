use super::*;

#[derive(Clone, Debug, PartialEq, Eq)]
pub(super) enum Ty {
    Null,
    Bool,
    Int,
    Decimal,
    Rational,
    Str,
    Ref(TargetKind),
    Optional(Box<Ty>),
    List(Box<Ty>),
}

impl Ty {
    pub fn parse(s: &str) -> Check<Self> {
        use Ty::*;
        let wrapped = |prefix| s.strip_prefix(prefix).and_then(|r| r.strip_suffix(')'));
        Ok(match s {
            "int" => Int,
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
                } else {
                    return Err(invalid(format!("unknown type {s}")));
                }
            }
            _ => return Err(invalid("type too long")),
        })
    }

    pub fn numeric(&self) -> bool {
        matches!(self, Self::Int | Self::Decimal | Self::Rational)
    }

    pub fn required(&self) -> &Self {
        if let Self::Optional(inner) = self {
            inner
        } else {
            self
        }
    }

    pub fn accepts(&self, actual: &Self) -> bool {
        self == actual
            || match self {
                Self::Optional(inner) => *actual == Self::Null || inner.accepts(actual.required()),
                Self::Ref(TargetKind::Any) => matches!(actual, Self::Ref(_)),
                _ => false,
            }
    }

    pub fn expect(&self, actual: &Self) -> Check<()> {
        if self.accepts(actual) {
            Ok(())
        } else {
            Err(error(
                ErrorCode::CompileError,
                format!("expected {self:?}, got {actual:?}"),
            ))
        }
    }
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

fn validate_field(field: &FieldSchema) -> Check<()> {
    use Ty::*;
    let ty = Ty::parse(&field.ty)?;
    if (field.min.is_some() || field.max.is_some()) && !ty.required().numeric()
        || matches!((field.min, field.max), (Some(a), Some(b)) if a > b)
    {
        return Err(invalid("invalid field bounds"));
    }
    let Some(default) = &field.default else {
        return Ok(());
    };
    // The wire representation preserves explicit null separately from omission.
    let mut pending = vec![(default, &ty)];
    while let Some((v, ty)) = pending.pop() {
        if v.is_null() && matches!(ty, Optional(_)) {
            continue;
        }
        let valid = match ty.required() {
            Bool => v.is_boolean(),
            Str => v.is_string(),
            Int => v.as_i64().is_some_and(|i| {
                field.min.is_none_or(|lo| i >= lo) && field.max.is_none_or(|hi| i <= hi)
            }),
            Decimal | Rational => {
                let text = v
                    .as_i64()
                    .map(|i| i.to_string())
                    .or_else(|| v.as_str().map(str::to_owned));
                let parse = |s: &str| -> Option<Value> {
                    if *ty.required() == Decimal {
                        Some(Value::Decimal(s.parse().ok()?))
                    } else {
                        Some(Value::Rational(s.parse().ok()?))
                    }
                };
                text.as_deref().and_then(parse).is_some_and(|n| {
                    field
                        .min
                        .and_then(|i| parse(&i.to_string()))
                        .is_none_or(|lo| n >= lo)
                        && field
                            .max
                            .and_then(|i| parse(&i.to_string()))
                            .is_none_or(|hi| n <= hi)
                })
            }
            List(inner) => v.as_array().is_some_and(|items| {
                pending.extend(items.iter().map(|item| (item, inner.as_ref())));
                true
            }),
            _ => false,
        };
        if !valid {
            return Err(invalid(format!("invalid default for {ty:?}")));
        }
    }
    Ok(())
}

fn fields(doc: &BlueprintDoc, path: &str, fields: &BTreeMap<String, FieldSchema>) -> Check<()> {
    for (name, field) in fields {
        let key = format!("{path}.fields.{name}");
        if !ident(name) {
            return Err(at(invalid("invalid field name"), doc, &key));
        }
        validate_field(field).map_err(|e| at(e, doc, &key))?;
    }
    Ok(())
}

pub(super) fn validate(packs: &Packages, plan: &mut CompiledPackSet) -> Check<()> {
    let mut components = Vec::new();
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
        for (name, facet) in &doc.scope_facets {
            fields(doc, &format!("scope_facets.{name}"), &facet.fields)?;
        }
        for (name, spec) in &doc.components {
            let path = format!("components.{name}");
            fields(doc, &path, &spec.fields)?;
            if spec.target == TargetKind::Node && spec.edge_index {
                return Err(at(
                    invalid("node component cannot have an edge index"),
                    doc,
                    &format!("{path}.edge_index"),
                ));
            }
            let id = CompTypeId(
                u32::try_from(components.len())
                    .map_err(|_| at(invalid("too many components"), doc, &path))?,
            );
            plan.comp_by_name
                .insert(format!("{}.{name}", doc.pack.id), id);
            components.push((doc, path, spec));
        }
    }
    let mut edges = BTreeMap::new();
    for (i, (doc, path, spec)) in components.iter().enumerate() {
        let id = CompTypeId(i as u32);
        let mut requires = vec![];
        let mut seen = BTreeSet::new();
        for (j, name) in spec.requires.iter().enumerate() {
            let locate = |e| at(e, doc, &format!("{path}.requires.{j}"));
            let dep = plan.comp_by_name[&packs.component(doc, name).map_err(locate)?];
            let other = components[dep.0 as usize].2;
            if !seen.insert(dep)
                || !Ty::Ref(other.target).accepts(&Ty::Ref(spec.target))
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
        let (doc, path, _) = &components[from.0 as usize];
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
