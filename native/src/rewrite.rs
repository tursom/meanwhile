//! Turn-private action queue and frozen-frame domain rules.
#[cfg(feature = "python")]
mod program;
#[cfg(feature = "python")]
mod queue;
#[cfg(feature = "python")]
mod rules;

#[cfg(feature = "python")]
pub fn register(m: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
    use pyo3::{types::PyModuleMethods, wrap_pyfunction};
    m.add_function(wrap_pyfunction!(rules::settle_rules, m)?)?;
    m.add_function(wrap_pyfunction!(queue::rewrite_dispatch, m)?)?;
    m.add_function(wrap_pyfunction!(queue::rewrite_record, m)?)?;
    m.add_function(wrap_pyfunction!(queue::rewrite_finish, m)?)?;
    Ok(())
}
