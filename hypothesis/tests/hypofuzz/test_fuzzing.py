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

from hypothesis import given, strategies as st

from tests.hypofuzz.common import fuzz_with_no_error

# high-level tests that fuzzing something does not produce an error


@pytest.mark.parametrize(
    "code",
    [
        """
    @given(st.integers())
    def test_trivial(n):
        assert isinstance(n, int)
    """,
        """
    @given(st.floats(allow_infinity=False, allow_nan=False) | st.integers())
    def test_targeting(v):
        target(v)
    """,
        """
    class TestClassBased:
        @given(st.integers())
        def test_a(self, n):
            assert isinstance(self, TestClassBased)
            assert isinstance(n, int)
    """,
        """
    class MyStateMachine(RuleBasedStateMachine):
        @rule(n=st.integers())
        def step(self, n):
            assert isinstance(n, int)

    TestMyStateMachine = MyStateMachine.TestCase
    """,
    ],
)
def test_fuzz_with_no_error(tmp_path, code):
    fuzz_with_no_error(tmp_path, code)


# this is a clear no-op success, butfails when running `hypothesis fuzz` on
# the hypofuzz test suite itself.
# Something about the observability callback on nested test functions?
@pytest.mark.skip(
    "broken, but nested @given is sufficiently rare that I'm deferring this"
)
@given(st.integers())
def test_nested(n):
    @given(st.integers())
    def f(m):
        pass

    f()
