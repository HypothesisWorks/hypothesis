# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import gc

import pytest

from hypothesis.internal.compat import PYPY

pytest_plugins = "pytester"

TESTSUITE = """
import os
import pytest
from hypothesis import given, strategies as st

class Sentinel:
    def __init__(self, write=os.write):
        self._write = write

    def __del__(self):
        self._write(2, b"SENTINEL_DELETED\\n")

@given(st.floats())
def test_a(x):
    pass

@pytest.mark.parametrize("x", [Sentinel()])
def test_b(x):
    pass
"""


@pytest.mark.skipif(
    PYPY or not hasattr(gc, "callbacks"), reason="CPython gc.callbacks only"
)
@pytest.mark.parametrize("plugin_disabled", [False, True])
def test_gc_callback_does_not_leak_parametrized_objects(pytester, plugin_disabled):
    # See https://github.com/HypothesisWorks/hypothesis/issues/5053
    # Hypothesis's gc.callbacks entry held junkdrawer's globals (including
    # pytest's AssertionRewritingHook __loader__ -> Config -> Session -> items)
    # alive past interpreter shutdown unless removed on exit.
    pytester.makepyfile(TESTSUITE)
    args = ["-q"]
    if plugin_disabled:
        args += ["-p", "no:hypothesispytest"]

    result = pytester.runpytest_subprocess(*args)
    result.assert_outcomes(passed=2)
    assert "SENTINEL_DELETED" in result.stderr.lines
