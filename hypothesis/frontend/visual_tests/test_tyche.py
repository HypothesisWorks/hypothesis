# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from hypothesis import (
    HealthCheck,
    assume,
    event,
    given,
    settings,
    strategies as st,
    target,
)


@given(st.lists(st.integers()))
def test_simple(l):
    if len(l) == 0:
        pass
    else:
        pass


@settings(suppress_health_check=[HealthCheck.filter_too_much])
@given(st.integers())
def test_almost_always_invalid(n):
    # we can't actually do assume(False), or hypothesis would error.
    # (and we can't xfail that because then hypofuzz won't collect it).
    assume(n == 0)


@given(st.lists(st.integers()), st.integers(), st.integers(), st.data())
def test_grab_bag(l, a, x, data):
    event(f"{x%2=}")
    target(x % 5, label="x%5")
    assume(a % 9)
    assume(len(l) > 0)
    data.draw(st.text("abcdef", min_size=a % 3), label="interactive")
