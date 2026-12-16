use super::{Obj, Workspace};
use crate::turn::edits::{Document, Edit, Extension, Fields};
use pyo3::{
    prelude::*,
    types::{IntoPyDict, PyDict, PyInt},
};

impl<'py> Document for Workspace<'py> {
    type Value = Obj<'py>;
    type Error = PyErr;

    fn map(&self) -> Obj<'py> {
        PyDict::new(self.py).into_any()
    }
    fn null(&self) -> Obj<'py> {
        self.py.None().into_bound(self.py)
    }
    fn get(&self, map: &Obj<'py>, key: &str) -> PyResult<Option<Obj<'py>>> {
        map.cast::<PyDict>()?.get_item(key)
    }
    fn set(&self, map: &Obj<'py>, key: &str, value: Obj<'py>) -> PyResult<()> {
        map.set_item(key, value)
    }
    fn remove(&self, map: &Obj<'py>, key: &str) -> PyResult<()> {
        map.call_method1("pop", (key, self.null()))?;
        Ok(())
    }
    fn is_null(&self, value: &Obj<'py>) -> bool {
        value.is_none()
    }
    fn is_integer(&self, value: &Obj<'py>) -> bool {
        value.is_exact_instance_of::<PyInt>()
    }
    fn adjust(&self, value: Obj<'py>, amount: Obj<'py>, increase: bool) -> PyResult<Obj<'py>> {
        if increase {
            value.add(amount)
        } else {
            value.sub(amount)
        }
    }
    fn property(&self, entry: &Obj<'py>, value: Obj<'py>, op: Option<&str>) -> PyResult<Obj<'py>> {
        let types = self.py.import("type_modules")?;
        let definitions = self.state.get_item("definitions")?;
        let field = types.call_method1("extension_field", (&definitions, entry))?;
        let change = match op {
            Some(key) => [(key, value)].into_py_dict(self.py)?.into_any(),
            None => value,
        };
        types.call_method1(
            "edit_property",
            (definitions, field, entry.get_item("value")?, change),
        )
    }
}

struct Models<'py> {
    contracts: Bound<'py, PyModule>,
    life: Bound<'py, PyModule>,
}

impl<'py> Models<'py> {
    fn delta(&self, value: &Obj<'py>) -> PyResult<Option<(Obj<'py>, bool)>> {
        if value.is_instance(&self.contracts.getattr("Increase")?)? {
            Ok(Some((value.getattr("increase")?, true)))
        } else if value.is_instance(&self.contracts.getattr("Decrease")?)? {
            Ok(Some((value.getattr("decrease")?, false)))
        } else {
            Ok(None)
        }
    }

    fn extension(&self, value: Obj<'py>) -> PyResult<Extension<Obj<'py>>> {
        let is = |name: &str| value.is_instance(&self.contracts.getattr(name)?);
        Ok(if value.is_none() {
            Extension::Remove
        } else if is("Extension")? || is("RegisteredExtension")? {
            let kwargs = [("mode", "json")].into_py_dict(value.py())?;
            Extension::Declare(value.call_method("model_dump", (), Some(&kwargs))?)
        } else if is("SetImportance")? {
            Extension::Importance(value.getattr("importance")?)
        } else if is("SetLife")? {
            let life = value.getattr("lifecycle")?;
            Extension::Life(if life.is_none() {
                life
            } else {
                life.call_method0("model_dump")?
            })
        } else if let Some((amount, increase)) = self.delta(&value)? {
            Extension::Delta { amount, increase }
        } else {
            Extension::Value(value.getattr("value")?)
        })
    }

    fn fields(&self, changes: &Obj<'py>) -> PyResult<Fields<Obj<'py>>> {
        let mut fields = Vec::new();
        for (key, value) in changes.cast::<PyDict>()? {
            let edit = if value.is_instance_of::<PyDict>() {
                Edit::Merge(self.fields(&value)?)
            } else if value.is_instance(&self.contracts.getattr("ExtensionEdits")?)? {
                let mut entries = Vec::new();
                for (name, change) in value.getattr("root")?.cast::<PyDict>()? {
                    entries.push((name.extract()?, self.extension(change)?));
                }
                Edit::Extensions(entries)
            } else if value.is_instance(&self.life.getattr("DetailEdits")?)? {
                let mut details = Vec::new();
                for (name, text) in value.getattr("root")?.cast::<PyDict>()? {
                    details.push((name.extract()?, (!text.is_none()).then_some(text)));
                }
                Edit::Details(details)
            } else if value.is_instance(&self.life.getattr("EntityLife")?)? {
                Edit::Set(value.call_method0("model_dump")?)
            } else if let Some((amount, increase)) = self.delta(&value)? {
                Edit::Delta { amount, increase }
            } else {
                Edit::Set(value)
            };
            fields.push((key.extract()?, edit));
        }
        Ok(fields)
    }
}

pub(super) fn read<'py>(workspace: &Workspace<'py>) -> PyResult<Fields<Obj<'py>>> {
    let models = Models {
        contracts: workspace.py.import("contracts")?,
        life: workspace.py.import("domains.lifecycle")?,
    };
    models.fields(&workspace.request.getattr("changes")?)
}
