//! Only schema-bound component fields are packed. The same string in a `str`
//! field, event, receipt or search document must never acquire an enum code.
use super::*;
use crate::EnumLayout;
use meanwhile_blueprint::{CompiledEnum, EnumTable};

type Components = BTreeMap<CompTypeId, Value>;

struct Dictionary {
    names: Vec<Option<Arc<str>>>,
    ids: BTreeMap<Arc<str>, u32>,
}

impl Dictionary {
    fn new(members: &[String], active: &CompiledEnum) -> Self {
        // Retired slots must not validate a write, even through the raw store.
        let names: Vec<Option<Arc<str>>> = members
            .iter()
            .map(|s| active.values.contains(s).then(|| Arc::from(s.as_str())))
            .collect();
        let ids = names
            .iter()
            .zip(0u32..)
            .filter_map(|(name, id)| Some((name.clone()?, id)))
            .collect();
        Self { names, ids }
    }

    fn name(&self, id: i64) -> Result<&str, KernelError> {
        usize::try_from(id)
            .ok()
            .and_then(|i| self.names.get(i))
            .and_then(Option::as_deref)
            .ok_or_else(corrupt)
    }

    fn convert(&self, value: &mut Value, encode: bool) -> Result<(), KernelError> {
        match value {
            Value::Null => Ok(()),
            Value::List(items) => items.iter_mut().try_for_each(|v| self.convert(v, encode)),
            Value::Str(name) if encode => {
                let id = self
                    .ids
                    .get(name.as_str())
                    .ok_or_else(|| invalid("unknown enum member"))?;
                *value = Value::Int(i64::from(*id));
                Ok(())
            }
            Value::Int(id) if !encode => {
                *value = Value::Str(self.name(*id)?.to_owned());
                Ok(())
            }
            _ if encode => Err(invalid("expected enum member name")),
            _ => Err(corrupt()),
        }
    }
}

fn corrupt() -> KernelError {
    KernelError::new(ErrorCode::StorageCorrupt, "invalid stored enum member")
}

#[derive(Default)]
pub struct Codec(BTreeMap<CompTypeId, Vec<(String, Arc<Dictionary>)>>);

impl Codec {
    pub(super) fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
    pub(super) fn new(
        schemas: &BTreeMap<CompTypeId, CompiledCompSchema>,
        layout: &EnumLayout,
        enums: &EnumTable,
    ) -> Self {
        let mut codec = Self::default();
        if layout.is_empty() {
            return codec;
        }
        let mut dictionaries = BTreeMap::new();
        for (id, schema) in schemas {
            for (field, spec) in &schema.fields {
                let mut ty = spec.ty.as_str();
                while let Some(inner) = ty
                    .strip_prefix("optional(")
                    .or_else(|| ty.strip_prefix("list("))
                    .and_then(|t| t.strip_suffix(')'))
                {
                    ty = inner;
                }
                if let Some(active) = enums.get(ty) {
                    let dict = dictionaries
                        .entry(ty)
                        .or_insert_with(|| Arc::new(Dictionary::new(&layout[ty], active)));
                    codec
                        .0
                        .entry(*id)
                        .or_default()
                        .push((field.clone(), dict.clone()));
                }
            }
        }
        codec
    }

    fn dictionary(&self, comp: CompTypeId, field: &str) -> Option<&Dictionary> {
        self.0
            .get(&comp)
            .and_then(|fields| fields.iter().find(|(key, _)| key == field))
            .map(|(_, dict)| dict.as_ref())
    }

    /// Do not let an invalid code silently select the final exhaustive arm.
    pub fn validate_code(
        &self,
        comp: CompTypeId,
        field: &str,
        code: i64,
    ) -> Result<(), KernelError> {
        self.dictionary(comp, field)
            .ok_or_else(corrupt)?
            .name(code)?;
        Ok(())
    }

    /// Resolve a textual literal or overlay field against this snapshot's IDs.
    pub fn code(&self, comp: CompTypeId, field: &str, name: &str) -> Result<i64, KernelError> {
        self.dictionary(comp, field)
            .and_then(|dict| dict.ids.get(name))
            .copied()
            .map(i64::from)
            .ok_or_else(|| invalid("unknown enum member"))
    }

    pub fn unpack(&self, id: CompTypeId, component: &mut Value) -> Result<(), KernelError> {
        self.component(id, component, false)
    }

    fn component(
        &self,
        id: CompTypeId,
        component: &mut Value,
        encode: bool,
    ) -> Result<(), KernelError> {
        if let Some(fields) = self.0.get(&id) {
            let Value::Map(values) = component else {
                return Err(if encode {
                    invalid("expected component fields")
                } else {
                    corrupt()
                });
            };
            for (field, dict) in fields {
                if let Some(value) = values.get_mut(field) {
                    dict.convert(value, encode)?;
                }
            }
        }
        Ok(())
    }

    fn convert(&self, components: &mut Components, encode: bool) -> Result<(), KernelError> {
        if self.0.is_empty() {
            return Ok(());
        }
        for (id, component) in components {
            self.component(*id, component, encode)?;
        }
        Ok(())
    }

    pub(super) fn encode(&self, components: &mut Components) -> Result<(), KernelError> {
        self.convert(components, true)
    }

    // Never copy an entity merely because another component uses enums.
    pub(super) fn decode<T: Clone>(
        &self,
        entity: &mut Arc<T>,
        components: fn(&T) -> &Components,
        edit: fn(&mut T) -> &mut Components,
    ) -> Result<(), KernelError> {
        if !self.0.is_empty() && components(entity).keys().any(|id| self.0.contains_key(id)) {
            self.convert(edit(Arc::make_mut(entity)), false)?;
        }
        Ok(())
    }
}

impl Metadata {
    pub(super) fn set_enum_layout(
        &mut self,
        layout: &EnumLayout,
        enums: &EnumTable,
    ) -> Result<(), KernelError> {
        if self.enum_encoding != (!enums.is_empty()).then_some(1) {
            return Err(invalid("incompatible enum storage format"));
        }
        if layout
            .values()
            .any(|members| u32::try_from(members.len()).is_err())
        {
            return Err(invalid("enum layout exceeds u32"));
        }
        self.enums = Codec::new(&self.schemas, layout, enums);
        Ok(())
    }
}

#[cfg(test)]
#[test]
fn packed_members_use_compact_integers_and_reject_retired_codes() {
    let members = [
        "pending".to_owned(),
        "retired".to_owned(),
        "processing".to_owned(),
    ];
    let dict = Dictionary::new(
        &members,
        &CompiledEnum {
            open: true,
            values: [members[0].clone(), members[2].clone()].into(),
        },
    );
    let original = Value::List(vec![Value::Null, Value::Str(members[2].clone())]);
    let mut packed = original.clone();
    dict.convert(&mut packed, true).unwrap();
    assert_eq!(packed, Value::List(vec![Value::Null, Value::Int(2)]));
    let bytes = |v: &Value| rmp_serde::to_vec(v).unwrap().len();
    assert_eq!(bytes(&original) - bytes(&packed), "processing".len());
    dict.convert(&mut packed, false).unwrap();
    assert_eq!(packed, original);
    assert!(dict
        .convert(&mut Value::Str(members[1].clone()), true)
        .is_err());
    for id in [-1, 1, 3] {
        assert_eq!(
            dict.convert(&mut Value::Int(id), false).unwrap_err().code,
            ErrorCode::StorageCorrupt
        );
    }
}
