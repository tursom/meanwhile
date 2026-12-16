//! Standard library handlers produce ordered component edits, never mutate the snapshot.
#[cfg(feature = "python")]
mod accounts;
#[cfg(feature = "python")]
mod actions;
#[cfg(feature = "python")]
mod clock;
#[cfg(feature = "python")]
mod quantities;

#[cfg(feature = "python")]
pub fn register(m: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
    use pyo3::{types::PyModuleMethods, wrap_pyfunction};
    m.add_function(wrap_pyfunction!(accounts::standard_account, m)?)?;
    m.add_function(wrap_pyfunction!(actions::standard_action, m)?)?;
    m.add_function(wrap_pyfunction!(clock::standard_physiology, m)?)?;
    m.add_function(wrap_pyfunction!(clock::standard_time_edits, m)?)?;
    Ok(())
}
