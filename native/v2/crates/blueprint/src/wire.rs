use super::*;
use serde::{de::Error, Deserializer};
use serde_json::Value as Json;

pub fn format<'de, D: Deserializer<'de>>(d: D) -> Result<String, D::Error> {
    let id = String::deserialize(d)?;
    if id == "meanwhile.blueprint/2" {
        Ok(id)
    } else {
        Err(D::Error::custom("expected meanwhile.blueprint/2"))
    }
}
pub fn default_value<'de, D: Deserializer<'de>>(d: D) -> Result<Option<Json>, D::Error> {
    BlueprintDoc::deserialize_raw(d).map(Some)
}
macro_rules! named_map {
    ($fn:ident,$ty:ident) => {
        pub fn $fn<'de, D: Deserializer<'de>>(d: D) -> Result<BTreeMap<String, $ty>, D::Error> {
            let mut items = BTreeMap::<String, $ty>::deserialize(d)?;
            for (name, item) in &mut items {
                item.name = name.clone();
            }
            Ok(items)
        }
    };
}
named_map!(indexes, IndexSpec);
named_map!(search_indexes, SearchIndexSpec);

// A duplicate assignment must fail before canonicalization can hide it.
pub fn unique_map<'de, D, T>(d: D) -> Result<BTreeMap<String, T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    struct Unique<T>(std::marker::PhantomData<T>);
    impl<'de, T: Deserialize<'de>> serde::de::Visitor<'de> for Unique<T> {
        type Value = BTreeMap<String, T>;

        fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            f.write_str("a map with unique field names")
        }

        fn visit_map<A: serde::de::MapAccess<'de>>(
            self,
            mut map: A,
        ) -> Result<Self::Value, A::Error> {
            let mut fields = BTreeMap::new();
            while let Some((key, value)) = map.next_entry()? {
                if fields.insert(key, value).is_some() {
                    return Err(A::Error::custom("duplicate field assignment"));
                }
            }
            Ok(fields)
        }
    }
    d.deserialize_map(Unique(std::marker::PhantomData))
}

// 两层映射都要拒绝重复键；普通 BTreeMap 反序列化会静默覆盖同名分支。
pub(super) fn unions<'de, D: Deserializer<'de>>(
    d: D,
) -> Result<BTreeMap<String, BTreeMap<String, String>>, D::Error> {
    #[derive(Deserialize)]
    struct Branches(#[serde(deserialize_with = "unique_map")] BTreeMap<String, String>);
    Ok(unique_map::<D, Branches>(d)?
        .into_iter()
        .map(|(k, v)| (k, v.0))
        .collect())
}

// Internally tagged enums buffer the map before decoding its fields. This loses
// serde_json's usual conversion of decimal object keys back to CompTypeId.
pub fn action_components<'de, D, C, E>(d: D) -> Result<BTreeMap<C, BTreeMap<String, E>>, D::Error>
where
    D: Deserializer<'de>,
    C: Ord + Deserialize<'de>,
    E: Deserialize<'de>,
{
    use serde::de::{MapAccess, Visitor};
    use std::marker::PhantomData;

    #[derive(Deserialize)]
    #[serde(untagged)]
    enum Key<C> {
        Native(C),
        Decimal(String),
    }
    struct Components<C, E>(PhantomData<(C, E)>);
    impl<'de, C: Ord + Deserialize<'de>, E: Deserialize<'de>> Visitor<'de> for Components<C, E> {
        type Value = BTreeMap<C, BTreeMap<String, E>>;

        fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
            f.write_str("a component map")
        }

        fn visit_map<A: MapAccess<'de>>(self, mut map: A) -> Result<Self::Value, A::Error> {
            let mut out = BTreeMap::new();
            while let Some(key) = map.next_key::<Key<C>>()? {
                let key = match key {
                    Key::Native(key) => key,
                    Key::Decimal(text) => {
                        let id = text.parse::<u32>().map_err(A::Error::custom)?;
                        C::deserialize(Json::from(id)).map_err(A::Error::custom)?
                    }
                };
                if out.insert(key, map.next_value()?).is_some() {
                    return Err(A::Error::custom("duplicate component key"));
                }
            }
            Ok(out)
        }
    }
    d.deserialize_map(Components(PhantomData))
}

fn invalid(message: impl Into<String>) -> KernelError {
    KernelError::new(ErrorCode::SchemaInvalid, message)
}

impl ValueTemplate {
    /// 跨包展开按结构化蓝图的体积计费，调用方无需依赖具体的序列化库。
    pub fn expansion_bytes(&self) -> Result<usize, KernelError> {
        serde_json::to_vec(self)
            .map(|data| data.len())
            .map_err(|_| invalid("invalid value template"))
    }
}

impl FieldSchema {
    pub fn in_bounds(&self, value: &Value) -> bool {
        if *value == Value::Null {
            return true;
        }
        if let Value::Float(f) = value {
            // Don't round an i64 bound to binary64. Saturation to i128 is
            // safe here because both endpoints lie outside the i64 range.
            return self
                .min
                .is_none_or(|lo| f.get().floor() as i128 >= i128::from(lo))
                && self
                    .max
                    .is_none_or(|hi| f.get().ceil() as i128 <= i128::from(hi));
        }
        let bound = |n: i64| -> Option<Value> {
            match value {
                Value::Int(_) => Some(Value::Int(n)),
                Value::Decimal(_) => Some(Value::Decimal(n.to_string().parse().ok()?)),
                Value::Rational(_) => Some(Value::Rational(n.to_string().parse().ok()?)),
                _ => None,
            }
        };
        self.min
            .is_none_or(|n| bound(n).is_some_and(|lo| *value >= lo))
            && self
                .max
                .is_none_or(|n| bound(n).is_some_and(|hi| *value <= hi))
    }

    /// Materialize a validated literal when a component is first attached.
    /// An explicit optional null is distinct from an absent default.
    pub fn default_literal(&self) -> Result<Option<Value>, KernelError> {
        fn literal(ty: &str, v: &Json) -> Result<Value, KernelError> {
            let bad = || invalid("invalid default literal");
            let inner = |prefix| ty.strip_prefix(prefix)?.strip_suffix(')');
            if let Some(t) = inner("optional(") {
                return if v.is_null() {
                    Ok(Value::Null)
                } else {
                    literal(t, v)
                };
            }
            if let Some(t) = inner("map(str,") {
                return v
                    .as_object()
                    .ok_or_else(bad)?
                    .iter()
                    .map(|(key, item)| Ok((key.clone(), literal(t, item)?)))
                    .collect::<Result<BTreeMap<_, _>, _>>()
                    .map(Value::Map);
            }
            if let Some(t) = inner("list(") {
                return v
                    .as_array()
                    .ok_or_else(bad)?
                    .iter()
                    .map(|item| literal(t, item))
                    .collect::<Result<Vec<_>, _>>()
                    .map(Value::List);
            }
            let number = || {
                v.as_i64()
                    .map(|i| i.to_string())
                    .or_else(|| v.as_str().map(str::to_owned))
                    .ok_or_else(bad)
            };
            Ok(match ty {
                "int" => Value::Int(v.as_i64().ok_or_else(bad)?),
                "float" => Value::Float(
                    v.as_f64()
                        .or_else(|| v.as_str()?.parse().ok())
                        .and_then(FiniteF64::new)
                        .ok_or_else(bad)?,
                ),
                "str" => Value::Str(v.as_str().ok_or_else(bad)?.into()),
                // Compiled enum types are qualified names. The compiler checks
                // membership against the merged table before using a default.
                name if name.contains('.') && !name.starts_with("record(") => {
                    Value::Str(v.as_str().ok_or_else(bad)?.into())
                }
                "bool" => Value::Bool(v.as_bool().ok_or_else(bad)?),
                "decimal" => Value::Decimal(number()?.parse().map_err(|_| bad())?),
                "rational" => Value::Rational(number()?.parse().map_err(|_| bad())?),
                _ => return Err(bad()),
            })
        }
        self.default
            .as_ref()
            .map(|v| literal(&self.ty, v))
            .transpose()
    }
}
impl BlueprintDoc {
    /// Decode untyped blueprint data (defaults or raw documents for a lock).
    /// Direct Json decoding would silently turn YAML/MessagePack non-finite
    /// numbers into null, which is valid for optional fields.
    pub fn deserialize_raw<'de, D: Deserializer<'de>, T: serde::de::DeserializeOwned>(
        d: D,
    ) -> Result<T, D::Error> {
        use serde_yaml::Value as Raw;
        fn finite(value: &Raw) -> bool {
            match value {
                Raw::Number(n) => n.as_f64().is_some_and(f64::is_finite),
                Raw::Sequence(items) => items.iter().all(finite),
                Raw::Mapping(items) => items.values().all(finite),
                Raw::Tagged(item) => finite(&item.value),
                _ => true,
            }
        }
        let raw = Raw::deserialize(d)?;
        if !finite(&raw) {
            return Err(D::Error::custom("non-finite blueprint number"));
        }
        T::deserialize(raw).map_err(D::Error::custom)
    }

    pub fn from_yaml(source: &str) -> Result<Self, KernelError> {
        let mut doc: Self = serde_yaml::from_str(source).map_err(|e| {
            let mut err = invalid(e.to_string());
            if let Some(pos) = e.location() {
                err.span = Some(SourceSpan {
                    pack_id: String::new(),
                    rule: String::new(),
                    line: pos.line() as u32,
                    col: pos.column() as u32,
                });
            }
            err
        })?;
        doc.spans = locations(source);
        Ok(doc)
    }
    pub fn from_json(source: &str) -> Result<Self, KernelError> {
        let mut doc: Self = serde_json::from_str(source).map_err(|e| invalid(e.to_string()))?;
        doc.spans = locations(source);
        Ok(doc)
    }
    pub fn from_cbor(bytes: &[u8]) -> Result<Self, KernelError> {
        let mut reader = Cbor(bytes);
        let value = reader.read(0)?;
        if !reader.0.is_empty() {
            return Err(invalid("trailing CBOR input"));
        }
        serde_json::from_value(value).map_err(|e| invalid(e.to_string()))
    }
    pub fn canonical_bytes(&self) -> Vec<u8> {
        // All maps are sorted. The source-location table is never part of the digest.
        serde_json::to_vec(self).expect("blueprint has string map keys and finite scalars")
    }
    pub fn span(&self, rule: &str) -> SourceSpan {
        let key = rule
            .strip_prefix(&format!("{}.", self.pack.id))
            .unwrap_or(rule);
        let mut path = key.replace('[', ".").replace(']', "");
        if let Some(template) = mw::template_path(&path) {
            if self.spans.contains_key(&template) {
                path = template;
            }
        }
        let (line, col) = loop {
            if let Some(pos) = self.spans.get(&path) {
                break *pos;
            }
            if let Some(i) = path.rfind('.') {
                path.truncate(i)
            } else {
                break (1, 1);
            }
        };
        SourceSpan {
            pack_id: self.pack.id.clone(),
            rule: rule.into(),
            line,
            col,
        }
    }
}
// Record block mapping and sequence locations separately from serde's typed decode.
fn locations(src: &str) -> BTreeMap<String, (u32, u32)> {
    let mut spans = BTreeMap::new();
    let mut stack: Vec<(usize, String)> = Vec::new();
    let mut counts = BTreeMap::<String, usize>::new();
    for (n, line) in src.lines().enumerate() {
        let mut s = line.trim_start();
        if s.is_empty() || s.starts_with('#') {
            continue;
        }
        let mut indent = line.len() - s.len();
        while stack.last().is_some_and(|(at, _)| *at >= indent) {
            stack.pop();
        }
        let mut parent = stack
            .last()
            .map(|(_, key)| format!("{key}."))
            .unwrap_or_default();
        let pos = (n as u32 + 1, indent as u32 + 1);
        if let Some(tail) = s.strip_prefix("- ") {
            let i = counts.entry(parent.clone()).or_default();
            let path = format!("{parent}{i}");
            *i += 1;
            spans.insert(path.clone(), pos);
            stack.push((indent, path.clone()));
            parent = format!("{path}.");
            s = tail;
            indent += 2;
        }
        if let Some((key, _)) = s.split_once(':') {
            let key = key.trim_matches([' ', '\'', '"', '{']);
            if key.is_empty() {
                continue;
            }
            let path = format!("{parent}{key}");
            spans.insert(path.clone(), (pos.0, indent as u32 + 1));
            if stack.len() == 1 {
                spans.entry(key.into()).or_insert(pos);
            }
            stack.push((indent, path));
        }
    }
    spans
}

// Blueprint CBOR is the deterministic JSON-compatible subset of RFC 8949.
// Decode definite-length containers without allocating from untrusted length hints.
struct Cbor<'a>(&'a [u8]);
impl<'a> Cbor<'a> {
    fn take(&mut self, n: usize) -> Result<&'a [u8], KernelError> {
        let (head, tail) = self
            .0
            .split_at_checked(n)
            .ok_or_else(|| invalid("truncated CBOR"))?;
        self.0 = tail;
        Ok(head)
    }
    fn read(&mut self, depth: u8) -> Result<Json, KernelError> {
        if depth > 96 {
            return Err(invalid("CBOR nesting limit"));
        }
        let head = self.take(1)?[0];
        let arg = match head & 31 {
            n @ 0..=23 => u64::from(n),
            n @ 24..=27 => self
                .take(1 << (n - 24))?
                .iter()
                .fold(0u64, |a, &x| (a << 8) | u64::from(x)),
            _ => return Err(invalid("invalid CBOR length")),
        };
        Ok(match head >> 5 {
            0 => arg.into(),
            1 if arg <= i64::MAX as u64 => (-1 - arg as i64).into(),
            3 => std::str::from_utf8(
                self.take(usize::try_from(arg).map_err(|_| invalid("CBOR length"))?)?,
            )
            .map_err(|_| invalid("CBOR UTF-8"))?
            .into(),
            4 => {
                let mut items = Vec::new();
                for _ in 0..arg {
                    items.push(self.read(depth + 1)?)
                }
                Json::Array(items)
            }
            5 => {
                let mut items = serde_json::Map::new();
                for _ in 0..arg {
                    let Json::String(key) = self.read(depth + 1)? else {
                        return Err(invalid("expected text key"));
                    };
                    if items.insert(key, self.read(depth + 1)?).is_some() {
                        return Err(invalid("duplicate key"));
                    }
                }
                Json::Object(items)
            }
            6 if arg == 55799 => self.read(depth + 1)?,
            7 if head == 244 => false.into(),
            7 if head == 245 => true.into(),
            7 if head == 246 => Json::Null,
            7 if matches!(head, 0xf9..=0xfb) => {
                let value = match head {
                    0xf9 => half(arg as u16)?,
                    0xfa => f64::from(f32::from_bits(arg as u32)),
                    _ => f64::from_bits(arg),
                };
                FiniteF64::new(value)
                    .ok_or_else(|| invalid("non-finite CBOR float"))?
                    .get()
                    .into()
            }
            _ => return Err(invalid("unsupported CBOR type")),
        })
    }
}

// RFC 8949 allows binary16 as the shortest encoding of an exact value.
fn half(bits: u16) -> Result<f64, KernelError> {
    let exponent = (bits >> 10) & 31;
    let fraction = f64::from(bits & 1023) / 1024.0;
    let magnitude = match exponent {
        31 => return Err(invalid("non-finite CBOR float")),
        0 => fraction / 16384.0,
        _ => (1.0 + fraction) * 2.0f64.powi(i32::from(exponent) - 15),
    };
    Ok(if bits >> 15 == 0 {
        magnitude
    } else {
        -magnitude
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn float(n: f64) -> Value {
        Value::Float(FiniteF64::new(n).unwrap())
    }

    #[test]
    fn guide_maps_are_strict_and_optional_null_is_not_an_absent_default() {
        let header = "format: meanwhile.blueprint/2\npack: {id: demo, version: 1}\n";
        let doc = BlueprintDoc::from_yaml(&format!(
            "{header}guide:\n  focus:\n    x: {{type: optional(int), default: null}}\n    y: {{type: optional(int)}}"
        )).unwrap();
        let bytes = doc.canonical_bytes();
        let restored = BlueprintDoc::from_json(std::str::from_utf8(&bytes).unwrap()).unwrap();
        let focus = restored.guide.unwrap().focus;
        assert_eq!(focus["x"].default, Some(Json::Null));
        assert_eq!(focus["y"].default, None);
        for bad in [
            "guide: {focus: {x: {type: float, default: .nan}}}",
            "guide: {lenses: {a: {views: [], typo: true}}}",
            "guide: {notes: [{text: sample, typo: true}]}",
            "guide: {components: {C: {fields: {x: a, x: b}}}}",
            "actions: {A: {required_perm: write, body: [], guide: {hide_empty: true}}}",
            "views: {V: {body: [], guide: {confirm: true}}}",
        ] {
            assert!(
                BlueprintDoc::from_yaml(&format!("{header}{bad}")).is_err(),
                "{bad}"
            );
        }
        assert!(serde_json::from_str::<PackGuide>(
            r#"{"focus":{"x":{"type":"int"},"x":{"type":"int"}}}"#
        )
        .is_err());
        assert!(serde_json::from_str::<ViewGuide>(r#"{"bind":{"p":"x","p":"y"}}"#).is_err());
    }

    #[test]
    fn tagged_float_requires_a_number_but_defaults_allow_finite_text() {
        let wire = r#"{"t":"float","v":1.25}"#;
        assert_eq!(serde_json::to_string(&float(1.25)).unwrap(), wire);
        assert_eq!(serde_json::from_str::<Value>(wire).unwrap(), float(1.25));
        assert!(serde_json::from_value::<Value>(json!({"t":"float", "v":"1.25"})).is_err());
        let field: FieldSchema = serde_json::from_value(json!({
            "type":"list(optional(float))", "default":[1.25, "-2e-1", 2, null]
        }))
        .unwrap();
        assert_eq!(
            field.default_literal().unwrap(),
            Some(Value::List(vec![
                float(1.25),
                float(-0.2),
                float(2.0),
                Value::Null,
            ]))
        );
        for bad in ["NaN", "inf", "-inf", "1e999"] {
            let field: FieldSchema =
                serde_json::from_value(json!({"type":"float", "default":bad})).unwrap();
            assert!(field.default_literal().is_err());
        }
        assert!(serde_yaml::from_str::<FieldSchema>(
            "type: list(optional(float))\ndefault: [.nan]"
        )
        .is_err());
    }

    #[test]
    fn float_bounds_do_not_round_large_integers() {
        let mut field = FieldSchema {
            ty: "float".into(),
            min: Some(-1),
            max: Some(2),
            default: None,
        };
        assert!(field.in_bounds(&float(-1.0)) && field.in_bounds(&float(2.0)));
        assert!(!field.in_bounds(&float(-1.25)) && !field.in_bounds(&float(2.25)));
        field.min = Some((1 << 53) + 1);
        field.max = Some(i64::MAX);
        assert!(!field.in_bounds(&float((1u64 << 53) as f64)));
        assert!(!field.in_bounds(&float((1u64 << 63) as f64)));
        assert!(field.in_bounds(&float((1u64 << 54) as f64)));
    }

    #[test]
    fn cbor_float_widths_are_finite_and_exact() {
        for raw in [
            &[0xf9, 0x3d, 0][..],
            &[0xfa, 0x3f, 0xa0, 0, 0],
            &[0xfb, 0x3f, 0xf4, 0, 0, 0, 0, 0, 0],
        ] {
            assert_eq!(Cbor(raw).read(0).unwrap(), json!(1.25));
        }
        assert!(Cbor(&[0xf9, 0x7c, 0]).read(0).is_err());
        assert!(Cbor(&[0xfa, 0x7f, 0xc0, 0, 0]).read(0).is_err());
    }
}
