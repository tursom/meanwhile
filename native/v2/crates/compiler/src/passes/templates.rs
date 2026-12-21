//! 导出的开放值模板在依赖图完整后实例化。应用表不是额外的可见性授权：
//! 模板和实参分别在各自的包中解析，只有形参替换位置可以引用经过验证的调用方类型。
use super::*;

const RECIPE: &str = "__mw_generic_recipe_";
const NUMBER: &[&str] = &["int", "float", "decimal", "rational"];

#[derive(Default)]
pub(super) struct Expansion {
    pub docs: Vec<BlueprintDoc>,
    // (定义包, 字段路径) -> 已在调用点验证的类型名。
    pub arguments: BTreeMap<String, BTreeMap<String, String>>,
}

#[derive(Default)]
struct Queue {
    pending: BTreeMap<String, ValueApplication>,
    seen: BTreeSet<String>,
    // 嵌套应用可能向其他包传递实参，按最初引入该名称的调用方检查，不扩大模板作用域。
    references: BTreeSet<(String, String)>,
}

fn primitive(name: &str) -> bool {
    NUMBER.contains(&name)
        || matches!(
            name,
            "str" | "bool" | "node" | "edge" | "ref" | "ref(node)" | "ref(edge)" | "ref(any)"
        )
}

fn qualified(owner: &str, name: &str) -> String {
    if name.contains('.') {
        name.to_owned()
    } else {
        format!("{owner}.{name}")
    }
}

impl Queue {
    fn request(
        &mut self,
        packs: &Packages,
        caller: &BlueprintDoc,
        app: &ValueApplication,
    ) -> Check<String> {
        let key =
            mw::value_symbol(&app.template, &app.arguments).map_err(|e| invalid(e.message))?;
        let full = qualified(&caller.pack.id, &key);
        let template = qualified(&caller.pack.id, &app.template);
        let (owner, base) = template.rsplit_once('.').unwrap();
        let local = full.rsplit('.').next().unwrap();
        packs.resolve(caller, &template, |doc, name| {
            doc.value_templates.contains_key(name)
                || doc.value_types.contains_key(local)
                || doc.components.contains_key(local)
        })?;
        // 仅有数值参数的模板和实体组件仍由前端有限展开，具体实例已在定义包中。
        let Some(spec) = packs.docs[owner].value_templates.get(base) else {
            return Ok(key);
        };
        if app.arguments.len() != spec.parameters.len() {
            return Err(invalid(format!(
                "{base} expects {} type arguments",
                spec.parameters.len()
            )));
        }
        for (param, arg) in spec.parameters.iter().zip(&app.arguments) {
            if spec.numeric.contains(param) && !NUMBER.contains(&arg.as_str()) {
                return Err(invalid(format!("{param} requires a number")));
            }
        }
        if self.seen.insert(full.clone()) {
            self.pending.insert(
                full,
                ValueApplication {
                    template,
                    arguments: app.arguments.clone(),
                },
            );
        }
        Ok(key)
    }

    fn reference(&mut self, caller: &BlueprintDoc, owner: &str, arg: &str) -> Check<()> {
        let (_, name) = mw::value_leaf(arg);
        if !primitive(name) {
            if !name.split('.').all(ident) {
                return Err(invalid("invalid type argument"));
            }
            self.references
                .insert((caller.pack.id.clone(), qualified(owner, name)));
        }
        Ok(())
    }
}

struct Instance<'a> {
    packs: &'a Packages<'a>,
    owner: &'a BlueprintDoc,
    template: &'a ValueTemplate,
    params: BTreeMap<&'a str, &'a str>,
    queue: &'a mut Queue,
    arguments: &'a mut BTreeMap<String, String>,
    steps: &'a mut usize,
}

impl Instance<'_> {
    // 每个容器只有一个叶类型，故替换无需解释表达式，也不会误改字段名、文案或字符串值。
    fn substitute(&mut self, ty: &str, depth: usize) -> Check<(String, bool)> {
        if depth > 16 || *self.steps == 0 {
            return Err(invalid("generic expansion exceeds package budget"));
        }
        *self.steps -= 1;
        let (start, name) = mw::value_leaf(ty);
        let (replacement, argument) = if let Some(&arg) = self.params.get(name) {
            (
                match arg {
                    "node" => "ref(node)",
                    "edge" => "ref(edge)",
                    _ => arg,
                }
                .to_owned(),
                true,
            )
        } else if name.starts_with("__mw_generic_recipe_type_") {
            (self.application(name, depth + 1, false)?, false)
        } else {
            return Ok((ty.to_owned(), false));
        };
        let mut result = ty.to_owned();
        result.replace_range(start..start + name.len(), &replacement);
        Ok((result, argument))
    }

    fn application(&mut self, key: &str, depth: usize, call: bool) -> Check<String> {
        let recipe = self
            .owner
            .value_applications
            .get(key)
            .ok_or_else(|| invalid("missing nested template application"))?;
        let target = recipe
            .template
            .rsplit_once('.')
            .map_or(self.owner.pack.id.as_str(), |p| p.0);
        let mut args = Vec::new();
        for arg in &recipe.arguments {
            let (ty, substituted) = self.substitute(arg, depth)?;
            let normalized = match ty.as_str() {
                "ref(node)" => "node",
                "ref(edge)" => "edge",
                _ => &ty,
            };
            if !substituted {
                self.queue
                    .reference(self.owner, &self.owner.pack.id, normalized)?;
            }
            args.push(mw::value_argument(normalized, &self.owner.pack.id, target));
        }
        if call {
            return mw::value_symbol(&recipe.template, &args).map_err(|e| invalid(e.message));
        }
        self.queue.request(
            self.packs,
            self.owner,
            &ValueApplication {
                template: recipe.template.clone(),
                arguments: args,
            },
        )
    }

    fn schema(&mut self, path: &str, schema: &mut ValueSchema) -> Check<()> {
        for (key, field) in &mut schema.fields {
            let (ty, substituted) = self.substitute(&field.ty, 0)?;
            let (_, target) = mw::value_leaf(&ty);
            if substituted && !primitive(target) && !target.contains('.') {
                // 实参显式指定了定义包的顶层类型时，不能被模板内部的同名局部类型遮蔽。
                let mut scope = path.split_once("::").map(|(_, suffix)| suffix);
                loop {
                    let candidate =
                        scope.map_or_else(|| target.to_owned(), |p| format!("{p}::{target}"));
                    if self.template.locals.contains_key(&candidate) {
                        return Err(invalid("type argument conflicts with a local component"));
                    }
                    let Some(parent) = scope else {
                        break;
                    };
                    scope = parent.rsplit_once("::").map(|(p, _)| p);
                }
            }
            if substituted && target.contains('.') {
                self.arguments.insert(
                    format!("value_types.{path}.fields.{key}"),
                    target.to_owned(),
                );
            }
            field.ty = ty;
        }
        // 规则中的泛型函数应用只替换调用标识符；字面量、参数与普通函数按定义包解析。
        for rule in schema.checks.values_mut() {
            if !rule.contains("__mw_generic_recipe_call_") {
                continue;
            }
            let tokens = expr::expression_tokens(rule).map_err(|e| *e)?;
            let mut text = String::new();
            for (i, token) in tokens.iter().enumerate() {
                if i > 0 {
                    text.push(' ');
                }
                if token.starts_with("__mw_generic_recipe_call_") && tokens.get(i + 1) == Some(&"(")
                {
                    text.push_str(&self.application(token, 1, true)?);
                } else {
                    text.push_str(token);
                }
            }
            *rule = text;
        }
        Ok(())
    }
}

pub(super) fn expand(packs: &Packages) -> Check<Expansion> {
    let mut out = Expansion::default();
    let mut queue = Queue::default();
    for &doc in &packs.order {
        for (name, template) in &doc.value_templates {
            let params: BTreeSet<_> = template.parameters.iter().collect();
            if !ident(name)
                || primitive(name)
                || name == "Map"
                || doc.value_types.contains_key(name)
                || doc.components.contains_key(name)
                || doc.enums.contains_key(name)
                || !(1..=2).contains(&params.len())
                || params.len() != template.parameters.len()
                || params.iter().any(|s| !ident(s) || primitive(s))
                || template.numeric.iter().any(|s| !params.contains(s))
            {
                return Err(at(
                    invalid("invalid value template"),
                    doc,
                    &format!("value_templates.{name}"),
                ));
            }
        }
        for (key, app) in &doc.value_applications {
            let path = format!("value_applications.{key}");
            if !(1..=2).contains(&app.arguments.len())
                || !app.template.split('.').all(ident)
                || app.arguments.iter().any(|ty| ty.len() > 128)
            {
                return Err(at(invalid("invalid value application"), doc, &path));
            }
            if key.starts_with(RECIPE) {
                continue;
            }
            let requested = queue
                .request(packs, doc, app)
                .map_err(|e| at(e, doc, &path))?;
            if requested != *key {
                return Err(at(invalid("invalid specialization name"), doc, &path));
            }
            let owner = app
                .template
                .rsplit_once('.')
                .map_or(doc.pack.id.as_str(), |p| p.0);
            for arg in &app.arguments {
                queue
                    .reference(doc, owner, arg)
                    .map_err(|e| at(e, doc, &path))?;
            }
        }
    }
    if queue.pending.is_empty() {
        return Ok(out);
    }
    let mut docs: BTreeMap<_, _> = packs.docs.iter().map(|(&id, &d)| (id, d.clone())).collect();
    let mut bytes = 8usize << 20;
    let mut steps = 200_000usize;
    while let Some((name, app)) = queue.pending.pop_first() {
        let (id, base) = app.template.rsplit_once('.').unwrap();
        let owner = packs.docs[id];
        let template = &owner.value_templates[base];
        let local = name.rsplit('.').next().unwrap();
        let output = docs.get_mut(id).unwrap();
        let cost = template.expansion_bytes()?;
        bytes = bytes
            .checked_sub(cost)
            .ok_or_else(|| invalid("generic expansion exceeds package byte budget"))?;
        let mut cx = Instance {
            packs,
            owner,
            template,
            params: template
                .parameters
                .iter()
                .zip(&app.arguments)
                .map(|(k, v)| (k.as_str(), v.as_str()))
                .collect(),
            queue: &mut queue,
            arguments: out.arguments.entry(id.to_owned()).or_default(),
            steps: &mut steps,
        };
        for (path, source) in std::iter::once((local.to_owned(), &template.body)).chain(
            template
                .locals
                .iter()
                .map(|(suffix, spec)| (format!("{local}::{suffix}"), spec)),
        ) {
            let mut schema = source.clone();
            cx.schema(&path, &mut schema)
                .map_err(|e| at(e, owner, &format!("value_templates.{base}")))?;
            // 同包导出的具体实例用于离线文档。重新编译仍以原模板为准，不能通过篡改缓存跳过规则。
            output.value_types.insert(path, schema);
        }
    }
    out.docs = docs.into_values().collect();
    let expanded = Packages::new(&out.docs)?;
    for (caller, ty) in queue.references {
        let doc = expanded.docs[caller.as_str()];
        expanded
            .resolve(doc, &ty, |owner, key| {
                owner.enums.contains_key(key)
                    || owner.value_types.contains_key(key)
                    || owner.value_unions.contains_key(key)
            })
            .map_err(|_| {
                at(
                    invalid(format!("unknown type {}", ty.rsplit('.').next().unwrap())),
                    doc,
                    "value_applications",
                )
            })?;
    }
    Ok(out)
}
