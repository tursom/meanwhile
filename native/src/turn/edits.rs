//! Typed changes, not JSON merge-patch: None is a value in an ordinary
//! field and a tombstone only inside detail and extension maps.

use super::Reject;

pub type Fields<V> = Vec<(String, Edit<V>)>;

pub enum Edit<V> {
    Set(V),
    Delta { amount: V, increase: bool },
    Merge(Fields<V>),
    Details(Vec<(String, Option<V>)>),
    Extensions(Vec<(String, Extension<V>)>),
}

pub enum Extension<V> {
    Remove,
    Declare(V),
    Importance(V),
    Life(V),
    Value(V),
    Delta { amount: V, increase: bool },
}

/// Values stay in the host's model representation, including unbounded
/// integers and registered types. Only the validated edit tree crosses over.
pub trait Document {
    type Value: Clone;
    type Error: From<Reject>;
    fn map(&self) -> Self::Value;
    fn null(&self) -> Self::Value;
    fn get(&self, map: &Self::Value, key: &str) -> Result<Option<Self::Value>, Self::Error>;
    fn set(&self, map: &Self::Value, key: &str, value: Self::Value) -> Result<(), Self::Error>;
    fn remove(&self, map: &Self::Value, key: &str) -> Result<(), Self::Error>;
    fn is_null(&self, value: &Self::Value) -> bool;
    fn is_integer(&self, value: &Self::Value) -> bool;
    fn adjust(
        &self,
        value: Self::Value,
        amount: Self::Value,
        increase: bool,
    ) -> Result<Self::Value, Self::Error>;
    fn property(
        &self,
        entry: &Self::Value,
        value: Self::Value,
        op: Option<&str>,
    ) -> Result<Self::Value, Self::Error>;
}

fn delta<D: Document>(
    doc: &D,
    map: &D::Value,
    key: &str,
    amount: D::Value,
    increase: bool,
) -> Result<(), D::Error> {
    let old = doc
        .get(map, key)?
        .filter(|v| doc.is_integer(v))
        .ok_or_else(|| Reject(format!("{key} 未初始化，不能增减")))?;
    doc.set(map, key, doc.adjust(old, amount, increase)?)
}

fn extension<D: Document>(
    doc: &D,
    entries: &D::Value,
    key: &str,
    edit: Extension<D::Value>,
) -> Result<(), D::Error> {
    let old = doc.get(entries, key)?;
    match edit {
        Extension::Remove => doc.remove(entries, key),
        Extension::Declare(value) => {
            if old.is_some() {
                return Err(Reject(format!("{key} 已声明，更新请只提交 value 或增减量")).into());
            }
            doc.set(entries, key, value)
        }
        change => {
            let entry = old.ok_or_else(|| Reject(format!("{key} 不存在或已到期，需先声明")))?;
            let registered = doc.get(&entry, "property")?.is_some();
            match change {
                Extension::Importance(value) => {
                    super::require(!registered, "注册属性的重要性由定义指定")?;
                    doc.set(&entry, "importance", value)
                }
                Extension::Life(life) => {
                    doc.set(&entry, "lifecycle", life)?;
                    doc.set(&entry, "remaining_minutes", doc.null())
                }
                Extension::Value(mut value) => {
                    if registered {
                        value = doc.property(&entry, value, None)?;
                    }
                    doc.set(&entry, "value", value)
                }
                Extension::Delta { amount, increase } if registered => {
                    let op = if increase { "increase" } else { "decrease" };
                    let value = doc.property(&entry, amount, Some(op))?;
                    doc.set(&entry, "value", value)
                }
                Extension::Delta { amount, increase } => {
                    delta(doc, &entry, "value", amount, increase)
                }
                Extension::Remove | Extension::Declare(_) => unreachable!(),
            }
        }
    }
}

pub fn apply<D: Document>(
    doc: &D,
    target: &D::Value,
    changes: Fields<D::Value>,
) -> Result<(), D::Error> {
    for (key, edit) in changes {
        let child = || -> Result<D::Value, D::Error> {
            if let Some(value) = doc.get(target, &key)?.filter(|v| !doc.is_null(v)) {
                return Ok(value);
            }
            let value = doc.map();
            doc.set(target, &key, value.clone())?;
            Ok(value)
        };
        match edit {
            Edit::Set(value) => doc.set(target, &key, value)?,
            Edit::Delta { amount, increase } => delta(doc, target, &key, amount, increase)?,
            Edit::Merge(fields) => apply(doc, &child()?, fields)?,
            Edit::Details(fields) => {
                let details = child()?;
                for (name, text) in fields {
                    match text {
                        Some(text) => doc.set(&details, &name, text)?,
                        None => doc.remove(&details, &name)?,
                    }
                }
            }
            Edit::Extensions(fields) => {
                let entries = child()?;
                for (name, edit) in fields {
                    extension(doc, &entries, &name, edit)?;
                }
            }
        }
    }
    Ok(())
}
