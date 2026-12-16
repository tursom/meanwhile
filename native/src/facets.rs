//! Branch-local facet settlement on the caller's private working copy.

#[cfg(feature = "python")]
mod turn;

#[cfg(feature = "python")]
pub fn register(m: &pyo3::Bound<'_, pyo3::types::PyModule>) -> pyo3::PyResult<()> {
    turn::register(m)
}
