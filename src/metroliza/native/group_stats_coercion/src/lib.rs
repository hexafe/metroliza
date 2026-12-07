use numpy::{IntoPyArray, PyArray1, PyReadonlyArray1};
use pyo3::exceptions::{PyTypeError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::PyFloat;

#[pyfunction]
fn coerce_sequence_to_float64<'py>(
    py: Python<'py>,
    values: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyArray1<f64>>> {
    if let Ok(array) = values.extract::<PyReadonlyArray1<'_, f64>>() {
        let out = array
            .as_slice()
            .map(|slice| slice.to_vec())
            .unwrap_or_else(|_| array.as_array().iter().copied().collect::<Vec<f64>>());
        return Ok(out.into_pyarray_bound(py));
    }

    // Python iterates the input and calls `float(value)` once per element;
    // mirror that for every element type. Only an exact `float` is read
    // directly (no conversion hook can run for it). Anything else, including
    // `bytes`, `str` and arbitrary objects, goes through `float()` itself, so
    // `TypeError`/`ValueError` become NaN and every other error propagates.
    let mut out = Vec::new();
    let float_type = py.get_type_bound::<PyFloat>();

    for item in values.iter()? {
        let item = item?;
        let value = if item.is_exact_instance_of::<PyFloat>() {
            item.extract::<f64>()?
        } else {
            match float_type.call1((&item,)) {
                Ok(number) => number.extract::<f64>()?,
                Err(error)
                    if error.is_instance_of::<PyTypeError>(py)
                        || error.is_instance_of::<PyValueError>(py) =>
                {
                    f64::NAN
                }
                Err(error) => return Err(error),
            }
        };
        out.push(value);
    }

    Ok(out.into_pyarray_bound(py))
}

#[pymodule]
fn _metroliza_group_stats_native(_py: Python<'_>, m: &Bound<'_, PyModule>) -> PyResult<()> {
    if let Some(version) = option_env!("METROLIZA_NATIVE_PRODUCT_VERSION") {
        m.add("METROLIZA_PRODUCT_VERSION", version)?;
    }
    m.add_function(wrap_pyfunction!(coerce_sequence_to_float64, m)?)?;
    Ok(())
}
