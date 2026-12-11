# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from types import SimpleNamespace

import pytest

from hypothesis import given, note, strategies as st
from hypothesis.extra.hypofuzz.bayes import (
    behaviors_per_input,
    behaviors_per_second,
    softmax,
)


@given(st.lists(st.floats(min_value=0, allow_nan=False, allow_infinity=False)))
def test_softmax(values):
    softmaxed = softmax(values)
    note(f"{softmaxed=}")
    assert all(0 <= v <= 1 for v in softmaxed)

    # check that softmax preserves ordering
    for i in range(len(values) - 1):
        if values[i] == values[i + 1]:
            assert softmaxed[i] == softmaxed[i + 1]
        if values[i] < values[i + 1]:
            # note <= and not < here, since softmax may round down small
            # differences in values to 0
            assert softmaxed[i] <= softmaxed[i + 1]
        if values[i] > values[i + 1]:
            assert softmaxed[i] >= softmaxed[i + 1]

    if values:
        assert sum(softmaxed) == pytest.approx(1)


def test_behavior_estimators():
    def target(*, since, ninputs=100, elapsed_time=10):
        provider = SimpleNamespace(
            since_new_behavior=since, ninputs=ninputs, elapsed_time=elapsed_time
        )
        return SimpleNamespace(provider=provider)

    assert behaviors_per_input(target(since=0)) == 1
    assert behaviors_per_input(target(since=4)) == 0.25
    assert behaviors_per_second(target(since=4)) == 2.5
    # we haven't run it yet
    assert behaviors_per_second(target(since=0, ninputs=0, elapsed_time=0)) == 1
