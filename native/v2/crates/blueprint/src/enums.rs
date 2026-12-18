use super::*;

impl CompiledPackSet {
    /// Rebind a locked source document for evolution without changing its digest.
    pub fn resolve_types(&self, doc: &BlueprintDoc) -> Result<BlueprintDoc, KernelError> {
        self.resolve_types_with(doc, |_| Ok(()))
    }

    /// Only compilation has the dependency graph. Check visibility there, before
    /// lowering, so even unused parameters and nested types get checked.
    pub fn resolve_types_with(
        &self,
        doc: &BlueprintDoc,
        mut visible: impl FnMut(&str) -> Result<(), KernelError>,
    ) -> Result<BlueprintDoc, KernelError> {
        let mut out = doc.clone();
        let mut bind = |ty: &mut String, path: String| -> Result<(), KernelError> {
            let invalid = || {
                let mut e =
                    KernelError::new(ErrorCode::SchemaInvalid, format!("unknown type {ty}"));
                e.span = Some(doc.span(&path));
                e
            };
            if ty.len() > 128 {
                return Err(invalid());
            }
            let mut leaf = ty.as_str();
            let mut offset = 0;
            while let Some(inner) = leaf
                .strip_prefix("optional(")
                .or_else(|| leaf.strip_prefix("list("))
                .and_then(|s| s.strip_suffix(')'))
            {
                offset += leaf.len() - inner.len() - 1;
                leaf = inner;
            }
            // Leave built-ins and unknown unqualified names to the ordinary
            // type parser. Only a local declaration can bind a short name.
            if !leaf.contains('.') && !doc.enums.contains_key(leaf) {
                return Ok(());
            }
            let name = if leaf.contains('.') {
                leaf.to_owned()
            } else {
                format!("{}.{leaf}", doc.pack.id)
            };
            if !self.enums.contains_key(&name) {
                return Err(invalid());
            }
            visible(&name).map_err(|mut e| {
                e.span = Some(doc.span(&path));
                e
            })?;
            if !leaf.contains('.') {
                ty.replace_range(offset..offset + leaf.len(), &name);
            }
            Ok(())
        };
        for (name, component) in &mut out.components {
            for (key, field) in &mut component.fields {
                bind(&mut field.ty, format!("components.{name}.fields.{key}"))?;
            }
        }
        for (name, facet) in &mut out.scope_facets {
            for (key, field) in &mut facet.fields {
                bind(&mut field.ty, format!("scope_facets.{name}.fields.{key}"))?;
            }
        }
        for (i, migration) in out.migrations.iter_mut().enumerate() {
            for (key, field) in &mut migration.params {
                bind(&mut field.ty, format!("migrations.{i}.params.{key}"))?;
            }
        }
        if let Some(installation) = &mut out.installation {
            for (key, field) in &mut installation.params {
                bind(&mut field.ty, format!("installation.params.{key}"))?;
            }
        }
        for (name, point) in &mut out.extension_points {
            bind(
                &mut point.returns,
                format!("extension_points.{name}.returns"),
            )?;
        }
        macro_rules! params {
            ($section:ident, $field:ident) => {
                for (name, item) in &mut out.$section {
                    for (key, ty) in &mut item.$field {
                        bind(
                            ty,
                            format!(
                                "{}.{name}.{}.{key}",
                                stringify!($section),
                                stringify!($field)
                            ),
                        )?;
                    }
                }
            };
        }
        params!(capabilities, params);
        params!(predicates, params);
        params!(extension_points, params);
        params!(occurrences, fields);
        params!(actions, params);
        params!(queries, params);
        params!(views, params);
        Ok(out)
    }
}
