use super::super::verify::{Domain, Expectation, Explore, Property};
use super::*;
use meanwhile_model::Value as Literal;

impl<'a> Parser<'_, 'a> {
    pub(super) fn verification(&mut self, span: Span) -> PResult<()> {
        let name = self.ident()?;
        if let Some(first) = self.unit.model_names.get(name) {
            let files = match self.mode {
                Mode::Standalone => &[][..],
                Mode::Member(files) => files,
            };
            return Err(span.error(format!(
                "duplicate verify model {name} (first at {})",
                first.label(files)
            )));
        }
        let mut model = Model {
            name: name.into(),
            span,
            domains: BTreeMap::new(),
            actions: Vec::new(),
            properties: Vec::new(),
        };
        let mut actions = BTreeSet::new();
        let mut properties = BTreeSet::new();
        let mut references = Vec::new();
        let mut predicates = Vec::new();
        self.note(SourceRole::Body);
        self.expect("{")?;
        while !self.eat("}") {
            let start = self.here().span;
            match self.ident()? {
                "domain" => {
                    let domain = self.ident()?;
                    if model.domains.contains_key(domain) {
                        return Err(start.error(format!("duplicate domain {domain}")));
                    }
                    self.expect("=")?;
                    model.domains.insert(domain.into(), self.domain()?);
                }
                "explore" => {
                    let action = self.name()?;
                    if !actions.insert(action.clone()) {
                        return Err(start.error(format!("duplicate explore {action}")));
                    }
                    self.expect("{")?;
                    let args = self.domain_bindings("}", &mut references)?;
                    model.actions.push(Explore {
                        action,
                        span: start,
                        args,
                    });
                }
                kind @ ("invariant" | "cover") => {
                    let property = self.ident()?;
                    if !properties.insert(property) {
                        return Err(start.error(format!("duplicate property {property}")));
                    }
                    if kind == "invariant" && self.eat("{") {
                        self.expect("expect")?;
                        self.expect("empty")?;
                        let view = self.name()?;
                        self.expect("(")?;
                        let bindings = self.domain_bindings(")", &mut references)?;
                        self.expect("}")?;
                        model.properties.push(Property {
                            name: property.into(),
                            span: start,
                            expect: Expectation::Empty,
                            bindings,
                            view,
                        });
                        continue;
                    }
                    let bindings = if self.eat("(") {
                        self.domain_bindings(")", &mut references)?
                    } else {
                        BTreeMap::new()
                    };
                    self.expect(":")?;
                    predicates.push(self.expr()?);
                    // Short, unambiguous names even for long source identifiers.
                    let view = format!(
                        "__mw_verify_{}_{}",
                        self.unit.model_names.len(),
                        model.properties.len()
                    );
                    self.check_unique(&format!("views.{view}"), start)?;
                    self.check_unique(&format!("queries.{view}"), start)?;
                    model.properties.push(Property {
                        name: property.into(),
                        span: start,
                        expect: if kind == "cover" {
                            Expectation::Cover
                        } else {
                            Expectation::Invariant
                        },
                        bindings,
                        view,
                    });
                }
                _ => return Err(start.error("expected domain, explore, invariant or cover")),
            }
        }
        // Resolve after the closing brace so a domain can be declared after use.
        for token in references {
            if !model.domains.contains_key(token.text) {
                return Err(token.span.error(format!("unknown domain {}", token.text)));
            }
        }
        if model.actions.is_empty() {
            return Err(span.error("verify requires at least one explore"));
        }
        if model.properties.is_empty() {
            return Err(span.error("verify requires at least one invariant or cover"));
        }

        // Commit only complete models. Business documents get neither view IR
        // nor source marks, but still check collisions in either source order.
        self.unit.model_names.insert(name.into(), span);
        for (property, predicate) in model
            .properties
            .iter()
            .filter(|p| p.expect != Expectation::Empty)
            .zip(predicates)
        {
            self.unit.verification_views.insert(property.view.clone());
            if self.models.is_some() {
                self.pending
                    .insert(format!("views.{}", property.view), property.span);
                self.unit.parsed.declarations.push(property_view(
                    property,
                    predicate,
                    &model.domains,
                ));
            }
        }
        if let Some(models) = &mut self.models {
            models.push(model);
        }
        Ok(())
    }

    fn domain(&mut self) -> PResult<Domain> {
        if self.eat("nodes") {
            self.expect("has")?;
            return Ok(Domain::Nodes(self.reference(SourceRole::Component)?));
        }
        let fresh = self.eat("fresh");
        let span = self.here().span;
        self.expect("[")?;
        let mut values = Vec::new();
        self.items("]", |p, t| {
            let value = match t.text {
                "true" | "false" => Literal::Bool(p.ident()? == "true"),
                s if s.starts_with(['\'', '"']) => Literal::Str(p.string()?),
                s if s == "-" || digits(s) => Literal::Int(p.integer()?),
                _ => return Err(t.span.error("expected int, bool or str domain literal")),
            };
            if values
                .first()
                .is_some_and(|first| literal_type(first) != literal_type(&value))
            {
                return Err(t.span.error("domain literals must have the same type"));
            }
            values.push(value);
            Ok(())
        })?;
        if values.is_empty() {
            return Err(span.error("empty domain"));
        }
        if fresh {
            return values
                .into_iter()
                .map(|v| match v {
                    Literal::Str(id) if !id.trim().is_empty() => Ok(id),
                    _ => Err(span.error("fresh requires nonempty node ID strings")),
                })
                .collect::<Result<_, _>>()
                .map(Domain::Fresh);
        }
        Ok(Domain::Values(values))
    }

    fn domain_bindings(
        &mut self,
        end: &str,
        references: &mut Vec<Token<'a>>,
    ) -> PResult<BTreeMap<String, String>> {
        let mut bindings = BTreeMap::new();
        while !self.eat(end) {
            let span = self.here().span;
            if end == ")" {
                self.note(SourceRole::Parameter);
            }
            let name = self.ident()?;
            if declarations::reserved(name) || bindings.contains_key(name) {
                return Err(span.error(format!("duplicate or reserved binding {name}")));
            }
            self.expect(":")?;
            references.push(self.here());
            bindings.insert(name.into(), self.ident()?.into());
            if end == ")" && self.text() != end {
                self.expect(",")?;
            }
        }
        Ok(bindings)
    }
}

fn literal_type(value: &Literal) -> &'static str {
    match value {
        Literal::Int(_) => "int",
        Literal::Bool(_) => "bool",
        Literal::Str(_) => "str",
        _ => unreachable!("only domain literals have parameter types"),
    }
}

fn property_view(
    property: &Property,
    predicate: Expr,
    domains: &BTreeMap<String, Domain>,
) -> Declaration {
    let mut params = Map::new();
    for (name, domain) in &property.bindings {
        let ty = match &domains[domain] {
            Domain::Nodes(_) => "ref(node)",
            Domain::Fresh(_) => "str",
            Domain::Values(values) => literal_type(&values[0]),
        };
        params.insert(name.clone(), ty.into());
    }
    let project = object([
        ("op", plain("project")),
        ("where", Node::Expr(predicate)),
        ("fields", plain(json!({"matched": "true"}))),
    ]);
    Declaration {
        section: "views".into(),
        name: property.view.clone(),
        spec: object([
            ("params", plain(params)),
            ("body", Node::Body(vec![(property.span, project)])),
        ]),
    }
}
