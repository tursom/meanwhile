//! Structural imports from the trusted adapter. Indexed components are attached
//! by actions so query indexes and the transaction scheduler remain consistent.
use super::*;
use meanwhile_model::BudgetMeter;
use meanwhile_model::{CompTypeId, Edge, EntityId, EntityRef, Generation, Node, Value};
use meanwhile_runtime::{check_component, validate_value_with_schema};
use meanwhile_store::initialize_graph;

type Fields = BTreeMap<String, Value>;
pub(super) type Components = BTreeMap<String, Fields>;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Link {
    src: NodeId,
    dst: NodeId,
    components: Components,
}

/// A privileged facet consisting of node references paired with generations.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Binding {
    facet: String,
    scope: ScopeId,
    owner: NodeId,
    nodes: BTreeMap<String, NodeId>,
}

impl Options {
    fn has_node(&self, scope: &ScopeId, id: &NodeId) -> bool {
        self.initial_nodes
            .get(scope)
            .is_some_and(|ids| ids.contains(id))
    }

    fn fields(
        &self,
        packs: &CompiledPackSet,
        schema: &BTreeMap<String, meanwhile_blueprint::FieldSchema>,
        mut fields: Fields,
    ) -> ResultOf<Value> {
        for (key, spec) in schema {
            if !fields.contains_key(key) {
                let default = spec
                    .default_literal()?
                    .ok_or_else(|| invalid("missing initial field"))?;
                fields.insert(key.clone(), default);
            }
            let value = &fields[key];
            validate_value_with_schema(value, &spec.ty, packs, &|entity| {
                Ok(match entity {
                    EntityRef::Persistent {
                        scope,
                        id: EntityId::Node(id),
                    } => self.has_node(scope, id),
                    EntityRef::Persistent {
                        scope,
                        id: EntityId::Edge(id),
                    } => self
                        .initial_edges
                        .get(scope)
                        .is_some_and(|links| links.contains_key(id)),
                    EntityRef::Ephemeral { .. } => false,
                })
            })?;
            if !spec.in_bounds(value) {
                return Err(invalid("initial field outside bounds"));
            }
        }
        if fields.len() != schema.len() {
            return Err(invalid("unknown initial field"));
        }
        Ok(Value::Map(fields))
    }

    fn components(
        &self,
        packs: &CompiledPackSet,
        components: &Components,
        budget: &mut BudgetMeter,
    ) -> ResultOf<BTreeMap<CompTypeId, Value>> {
        components
            .iter()
            .map(|(name, fields)| {
                let id = *packs
                    .comp_by_name
                    .get(name)
                    .ok_or_else(|| invalid("unknown initial component"))?;
                if packs.indexes.values().any(|i| i.target_component == id)
                    || packs
                        .search_indexes
                        .values()
                        .any(|i| i.target_component == id)
                {
                    return Err(invalid("indexed component requires an action"));
                }
                let value = self.fields(packs, &packs.comp_schemas[&id].fields, fields.clone())?;
                check_component(packs, id, &value, budget)?;
                Ok((id, value))
            })
            .collect()
    }

    fn binding(&self, packs: &CompiledPackSet, binding: &Binding) -> ResultOf<Value> {
        let (pack, name) = binding
            .facet
            .rsplit_once('.')
            .ok_or_else(|| invalid("invalid facet"))?;
        let doc = self
            .docs
            .iter()
            .find(|doc| doc.pack.id == pack)
            .ok_or_else(|| invalid("undeclared privileged facet"))?;
        let resolved = packs.resolve_types(doc)?;
        let facet = resolved
            .scope_facets
            .get(name)
            .filter(|facet| facet.privileged)
            .ok_or_else(|| invalid("undeclared privileged facet"))?;
        if !self.has_node(&binding.scope, &binding.owner) || binding.nodes.is_empty() {
            return Err(invalid("invalid binding owner or empty binding"));
        }
        let mut fields = Fields::new();
        for (name, id) in &binding.nodes {
            fields.insert(
                name.clone(),
                Value::Ref(EntityRef::Persistent {
                    scope: binding.scope.clone(),
                    id: EntityId::Node(id.clone()),
                }),
            );
            fields.insert(format!("{name}_generation"), Value::Int(1));
        }
        self.fields(packs, &facet.fields, fields)
    }

    pub(super) fn bootstrap(
        &self,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
    ) -> ResultOf<BTreeSet<EntityRef>> {
        let mut protected = BTreeSet::new();
        // 初始化没有调用方预算；整批节点与边共用一个有界计量器。
        let mut budget = BudgetMeter::new(Default::default());
        if !self.initial_nodes.is_empty()
            || !self.initial_components.is_empty()
            || !self.initial_edges.is_empty()
            || !self.initial_bindings.is_empty()
        {
            if self.binding_keys.iter().ne(self.initial_bindings.keys()) {
                return Err(invalid("binding key mismatch"));
            }
            let mut nodes = Vec::new();
            let mut edges = Vec::new();
            for (scope, items) in &self.initial_components {
                if items.keys().any(|id| !self.has_node(scope, id)) {
                    return Err(invalid("unknown initial node"));
                }
            }
            for (scope, ids) in &self.initial_nodes {
                for id in ids {
                    let components = self
                        .initial_components
                        .get(scope)
                        .and_then(|items| items.get(id))
                        .map(|c| self.components(packs, c, &mut budget))
                        .transpose()?
                        .unwrap_or_default();
                    nodes.push((
                        scope.clone(),
                        Node {
                            id: id.clone(),
                            generation: Generation(1),
                            components,
                        },
                    ));
                }
            }
            for (scope, links) in &self.initial_edges {
                for (id, link) in links {
                    if !self.has_node(scope, &link.src) || !self.has_node(scope, &link.dst) {
                        return Err(invalid("unknown edge endpoint"));
                    }
                    edges.push((
                        scope.clone(),
                        Edge {
                            id: id.clone(),
                            src: link.src.clone(),
                            dst: link.dst.clone(),
                            generation: Generation(1),
                            components: self.components(packs, &link.components, &mut budget)?,
                        },
                    ));
                }
            }
            let facets = self
                .initial_bindings
                .iter()
                .map(|(key, binding)| {
                    Ok((
                        format!("privileged_facets/{key}"),
                        self.binding(packs, binding)?,
                    ))
                })
                .collect::<ResultOf<_>>()?;
            initialize_graph(store, nodes, edges, facets)?;
        }
        if !self.binding_keys.is_empty() {
            let snapshot = store.open_snapshot("main", None)?;
            for key in &self.binding_keys {
                let stale = || {
                    KernelError::new(
                        ErrorCode::VersionConflict,
                        "missing or stale privileged binding",
                    )
                };
                let Some(Value::Map(fields)) =
                    snapshot.read_audit(&format!("privileged_facets/{key}"))?
                else {
                    return Err(stale());
                };
                for (name, value) in &fields {
                    if let Value::Ref(EntityRef::Persistent {
                        scope,
                        id: EntityId::Node(id),
                    }) = value
                    {
                        let node = snapshot.read_node(scope, id)?.ok_or_else(stale)?;
                        let generation = i64::try_from(node.generation.0).map_err(|_| stale())?;
                        if fields.get(&format!("{name}_generation"))
                            != Some(&Value::Int(generation))
                        {
                            return Err(stale());
                        }
                        protected.insert(EntityRef::Persistent {
                            scope: scope.clone(),
                            id: EntityId::Node(id.clone()),
                        });
                    }
                }
            }
        }
        Ok(protected)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use meanwhile_model::Revision;

    #[test]
    fn bootstrap_checks_enum_members_before_publication_and_resolves_facet_defaults() {
        let doc = BlueprintDoc::from_yaml(
            "format: meanwhile.blueprint/2
pack: {id: test.init, version: 1}
enums:
  Status: {values: [ready]}
components:
  Item:
    target: node
    fields: {states: {type: 'list(optional(Status))'}}
scope_facets:
  Owner:
    privileged: true
    fields:
      item: {type: 'ref(node)'}
      item_generation: {type: int}
      state: {type: Status, default: ready}",
        )
        .unwrap();
        let packs = compile(std::slice::from_ref(&doc)).unwrap();
        let store = MemoryBackend::new(&packs, vec![]);
        let scope = ScopeId("s".into());
        let id = NodeId("n".into());
        let binding = Binding {
            facet: "test.init.Owner".into(),
            scope: scope.clone(),
            owner: id.clone(),
            nodes: BTreeMap::from([("item".into(), id.clone())]),
        };
        let mut options = Options {
            docs: vec![doc],
            initial_nodes: BTreeMap::from([(scope.clone(), BTreeSet::from([id.clone()]))]),
            initial_bindings: BTreeMap::from([("owner".into(), binding)]),
            binding_keys: BTreeSet::from(["owner".into()]),
            ..Default::default()
        };
        let components = |state: &str| {
            let states = Value::List(vec![Value::Null, Value::Str(state.into())]);
            let fields = Fields::from([("states".into(), states)]);
            let items = Components::from([("test.init.Item".into(), fields)]);
            BTreeMap::from([(scope.clone(), BTreeMap::from([(id.clone(), items)]))])
        };
        options.initial_components = components("unknown");
        assert_eq!(
            options.bootstrap(&store, &packs).unwrap_err().code,
            ErrorCode::SchemaInvalid
        );
        assert_eq!(
            store.open_snapshot("main", None).unwrap().revision(),
            Revision(0)
        );
        options.initial_components = components("ready");
        assert_eq!(options.bootstrap(&store, &packs).unwrap().len(), 1);
        let snapshot = store.open_snapshot("main", None).unwrap();
        let Some(Value::Map(fields)) = snapshot.read_audit("privileged_facets/owner").unwrap()
        else {
            panic!()
        };
        assert_eq!(fields["state"], Value::Str("ready".into()));
    }
}
