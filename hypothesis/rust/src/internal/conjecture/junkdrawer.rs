// This file is part of Hypothesis, which may be found at
// https://github.com/HypothesisWorks/hypothesis/
//
// Copyright the Hypothesis Authors.
// Individual contributors are listed in AUTHORS.rst and the git log.
//
// This Source Code Form is subject to the terms of the Mozilla Public License,
// v. 2.0. If a copy of the MPL was not distributed with this file, You can
// obtain one at https://mozilla.org/MPL/2.0/.

#[pyo3::pymodule]
pub(crate) mod junkdrawer {
    use pyo3::prelude::*;
    use std::collections::HashMap;
    use std::sync::Mutex;
    use std::time::Instant;

    struct GcTime {
        start: Option<Instant>,
        cumulative: f64,
    }

    static GC_TIME: Mutex<GcTime> = Mutex::new(GcTime {
        start: None,
        cumulative: 0.0,
    });

    /// A callback for `gc.callbacks`, to measure the time spent in gc.
    ///
    /// This must not execute any Python bytecode. Python runs signal handlers
    /// between bytecodes, and discards any exception from a gc callback. So if the
    /// user pressed ctrl-c during a gc, and this were a Python function, it would
    /// raise a KeyboardInterrupt in here that nobody ever saw.
    #[pyfunction]
    pub fn gc_callback(phase: &str, info: HashMap<String, f64>) {
        let _ = info;
        let now = Instant::now();
        let mut time = GC_TIME.lock().unwrap();
        match phase {
            "start" => time.start = Some(now),
            "stop" => {
                if let Some(start) = time.start.take() {
                    time.cumulative += (now - start).as_secs_f64();
                }
            }
            _ => {}
        }
    }

    #[pyfunction]
    pub fn gc_callback_time() -> f64 {
        GC_TIME.lock().unwrap().cumulative
    }
}
