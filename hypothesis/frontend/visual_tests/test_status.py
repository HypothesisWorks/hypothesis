# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import secrets

import pytest

from hypothesis import given, strategies as st


@given(st.integers())
def test_failed(n):
    assert n < 100


@given(st.integers())
def test_running(n):
    pass


# Hypothesis doesn't control secrets, so replaying an input can take the other branch
@given(st.integers())
def test_unstable(n):
    if secrets.randbelow(30) == 0:
        pass


@given(st.integers())
def test_very_unstable(n):
    if secrets.randbelow(2) == 0:
        pass


@given(st.integers())
def test_skipped_dynamically(n):
    if n > 100:
        pytest.skip()


class TestUnittest:
    @given(st.integers())
    def test_skipped_dynamically(self, n):
        if n > 100:
            pytest.skip()
