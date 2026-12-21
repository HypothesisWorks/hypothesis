# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import pytest

from hypothesis import Phase, given, settings, strategies as st
from hypothesis.database import InMemoryExampleDatabase


@settings(database=None)
@given(st.integers())
def test_differing_database_1(n):
    pass


@settings(database=InMemoryExampleDatabase())
@given(st.integers())
def test_differing_database_2(n):
    pass


@pytest.mark.skip
@given(st.integers())
def test_skip(n):
    pass


@pytest.mark.skipif(True, reason="unconditional skip")
@given(st.integers())
def test_skipif(n):
    pass


@pytest.mark.xfail
@given(st.integers())
def test_xfail(n):
    pass


@settings(phases=set(Phase) - {Phase.generate})
@given(st.integers())
def test_no_generate_phase(n):
    pass


@settings(derandomize=True)
@given(st.integers())
def test_sets_derandomize(n):
    pass


# TODO: visual tests for _skip_because("error") and _skip_because("not_a_function")
