// This file is part of Hypothesis, which may be found at
// https://github.com/HypothesisWorks/hypothesis/
//
// Copyright the Hypothesis Authors.
// Individual contributors are listed in AUTHORS.rst and the git log.
//
// This Source Code Form is subject to the terms of the Mozilla Public License,
// v. 2.0. If a copy of the MPL was not distributed with this file, You can
// obtain one at https://mozilla.org/MPL/2.0/.

/// Callbacks for `gc.callbacks`, to stop tracing while the garbage collector runs.
///
/// Like `gc_callback` in `junkdrawer.rs`, these must not execute any Python
/// bytecode, or we could lose a KeyboardInterrupt. The state they change stays in
/// the `globals()` of `hypothesis.internal.branches`, where it's quick to look up
/// for every event which the tracer hears about.
#[pyo3::pymodule]
pub(crate) mod branches {
    use pyo3::exceptions::PyKeyError;
    use pyo3::prelude::*;
    use pyo3::types::{PyDict, PyTuple};

    fn get<'py>(globals: &Bound<'py, PyDict>, name: &str) -> PyResult<Bound<'py, PyAny>> {
        globals
            .get_item(name)?
            .ok_or_else(|| PyKeyError::new_err(name.to_owned()))
    }

    #[pyfunction]
    pub fn pause_for_gc(
        globals: &Bound<'_, PyDict>,
        phase: &str,
        _info: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        if phase != "start" || !get(globals, "_paused")?.is_none() {
            return Ok(());
        }
        let py = globals.py();
        if get(globals, "HAS_MONITORING")?.is_truthy()? {
            let me = get(globals, "threading")?.call_method0("get_ident")?;
            if get(globals, "_owner")?.eq(me)? {
                let collecting = get(globals, "_collecting")?;
                let lines = get(globals, "_collecting_lines")?;
                globals.set_item("_paused", (collecting, lines))?;
                globals.set_item("_collecting", py.None())?;
                globals.set_item("_collecting_lines", py.None())?;
            }
        } else {
            // only on Python < 3.12
            let sys = get(globals, "sys")?;
            let trace = sys.call_method0("gettrace")?;
            if let Some(tracer) = trace.getattr_opt("__self__")? {
                if tracer.is_instance(&get(globals, "Tracer")?)? {
                    globals.set_item("_paused", trace)?;
                    sys.call_method1("settrace", (py.None(),))?;
                }
            }
        }
        Ok(())
    }

    #[pyfunction]
    pub fn resume_after_gc(
        globals: &Bound<'_, PyDict>,
        phase: &str,
        _info: &Bound<'_, PyAny>,
    ) -> PyResult<()> {
        let paused = get(globals, "_paused")?;
        if phase != "stop" || paused.is_none() {
            return Ok(());
        }
        if get(globals, "HAS_MONITORING")?.is_truthy()? {
            let paused = paused.cast::<PyTuple>()?;
            globals.set_item("_collecting", paused.get_item(0)?)?;
            globals.set_item("_collecting_lines", paused.get_item(1)?)?;
        } else {
            // only on Python < 3.12
            get(globals, "sys")?.call_method1("settrace", (paused,))?;
        }
        globals.set_item("_paused", globals.py().None())
    }
}
