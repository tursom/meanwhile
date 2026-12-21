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
        self.resolve_types_at(doc, |name, _| visible(name))
    }

    /// 模板实参仅在其替换的具体字段位置使用调用包的可见域，不对整个模板包开放反向依赖。
    pub fn resolve_types_at(
        &self,
        doc: &BlueprintDoc,
        mut visible: impl FnMut(&str, &str) -> Result<(), KernelError>,
    ) -> Result<BlueprintDoc, KernelError> {
        let mut out = doc.clone();
        let mut bind =
            |ty: &mut String, path: String, scope: Option<&str>| -> Result<(), KernelError> {
                let invalid = || {
                    let mut e =
                        KernelError::new(ErrorCode::SchemaInvalid, format!("unknown type {ty}"));
                    e.span = Some(doc.span(&path));
                    e
                };
                if ty.len() > 128 {
                    return Err(invalid());
                }
                let (offset, leaf) = mw::value_leaf(ty);
                // 内部标记不是手写蓝图的逃生口。局部类型只能由当前声明的词法链找到，
                // 不能通过限定名从其他组件或依赖包中取出。
                if leaf.contains("record(") || leaf.contains("::") {
                    return Err(invalid());
                }
                let mut owner = scope;
                if !leaf.contains('.') {
                    while let Some(current) = owner {
                        let local = format!("{current}::{leaf}");
                        if doc.value_types.contains_key(&local) {
                            // 匿名类型的生成名只用于序列化，其他字段不能借生成名复用它。
                            if let Some(key) = leaf.strip_prefix("__mw_field_") {
                                if Some(current) != scope
                                    || !path.ends_with(&format!(".fields.{key}"))
                                {
                                    return Err(invalid());
                                }
                            }
                            let bound = format!("record({}.{local})", doc.pack.id);
                            ty.replace_range(offset..offset + leaf.len(), &bound);
                            return Ok(());
                        }
                        owner = current.rsplit_once("::").map(|pair| pair.0);
                    }
                }
                // Leave built-ins and unknown unqualified names to the ordinary
                // type parser. Only a local declaration can bind a short name.
                if !leaf.contains('.')
                    && !doc.enums.contains_key(leaf)
                    && !doc.value_types.contains_key(leaf)
                    && !doc.value_unions.contains_key(leaf)
                {
                    return Ok(());
                }
                let name = if leaf.contains('.') {
                    leaf.to_owned()
                } else {
                    format!("{}.{leaf}", doc.pack.id)
                };
                let record =
                    self.value_types.contains_key(&name) || self.value_unions.contains_key(&name);
                if !record && !self.enums.contains_key(&name) {
                    return Err(invalid());
                }
                visible(&name, &path).map_err(|mut e| {
                    e.span = Some(doc.span(&path));
                    e
                })?;
                if record {
                    ty.replace_range(offset..offset + leaf.len(), &format!("record({name})"));
                } else if !leaf.contains('.') {
                    ty.replace_range(offset..offset + leaf.len(), &name);
                }
                Ok(())
            };
        for (name, value) in &mut out.value_types {
            for (key, field) in &mut value.fields {
                bind(
                    &mut field.ty,
                    format!("value_types.{name}.fields.{key}"),
                    Some(name),
                )?;
            }
        }
        for (name, component) in &mut out.components {
            for (key, field) in &mut component.fields {
                bind(
                    &mut field.ty,
                    format!("components.{name}.fields.{key}"),
                    Some(name),
                )?;
            }
        }
        for (name, facet) in &mut out.scope_facets {
            for (key, field) in &mut facet.fields {
                bind(
                    &mut field.ty,
                    format!("scope_facets.{name}.fields.{key}"),
                    None,
                )?;
            }
        }
        for (i, migration) in out.migrations.iter_mut().enumerate() {
            for (key, field) in &mut migration.params {
                bind(&mut field.ty, format!("migrations.{i}.params.{key}"), None)?;
            }
        }
        if let Some(installation) = &mut out.installation {
            for (key, field) in &mut installation.params {
                bind(&mut field.ty, format!("installation.params.{key}"), None)?;
            }
        }
        for (name, point) in &mut out.extension_points {
            bind(
                &mut point.returns,
                format!("extension_points.{name}.returns"),
                None,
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
                            None,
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
