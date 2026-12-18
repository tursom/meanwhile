//! Structural imports from the trusted adapter. Indexed components are attached
//! by actions so query indexes and the transaction scheduler remain consistent.
use super::*;
use meanwhile_model::{CompTypeId, Edge, EntityId, EntityRef, Generation, Node, Value};
use meanwhile_runtime::validate_value;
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
            validate_value(value, &spec.ty, &|entity| {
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
                Ok((
                    id,
                    self.fields(&packs.comp_schemas[&id].fields, fields.clone())?,
                ))
            })
            .collect()
    }

    fn binding(&self, binding: &Binding) -> ResultOf<Value> {
        let (pack, name) = binding
            .facet
            .rsplit_once('.')
            .ok_or_else(|| invalid("invalid facet"))?;
        let facet = self
            .docs
            .iter()
            .find(|doc| doc.pack.id == pack)
            .and_then(|doc| doc.scope_facets.get(name))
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
        self.fields(&facet.fields, fields)
    }

    pub(super) fn bootstrap(
        &self,
        store: &dyn WorldStore,
        packs: &CompiledPackSet,
    ) -> ResultOf<BTreeSet<EntityRef>> {
        let mut protected = BTreeSet::new();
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
                        .map(|c| self.components(packs, c))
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
                            components: self.components(packs, &link.components)?,
                        },
                    ));
                }
            }
            let facets = self
                .initial_bindings
                .iter()
                .map(|(key, binding)| {
                    Ok((format!("privileged_facets/{key}"), self.binding(binding)?))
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
