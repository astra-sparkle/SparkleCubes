use alpm::Alpm;
use pyo3::exceptions::PyRuntimeError;
use pyo3::prelude::*;

#[pyfunction]
fn get_local_packages_count() -> PyResult<usize> {
    let alpm = Alpm::new("/", "/var/lib/pacman")
        .map_err(|error| PyRuntimeError::new_err(error.to_string()))?;
    Ok(alpm.localdb().pkgs().len())
}

#[pymodule]
fn rust_alpm(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_function(wrap_pyfunction!(get_local_packages_count, module)?)?;
    Ok(())
}
