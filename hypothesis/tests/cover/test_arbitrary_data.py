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
from pytest import raises

from hypothesis import Phase, find, given, settings, strategies as st
from hypothesis.errors import InvalidArgument

from tests.common.utils import checks_deprecated_behaviour

# The explain phase may append comments to draw output, which we don't want in these tests
no_explain = settings(phases=set(settings.default.phases) - {Phase.explain})


@given(st.integers(), st.data())
def test_conditional_draw(x, data):
    y = data.draw(st.integers(min_value=x))
    assert y >= x


def test_prints_on_failure():
    @no_explain
    @given(st.data())
    def test(data):
        x = data.draw(st.lists(st.integers(0, 10), min_size=2))
        y = data.draw(st.sampled_from(x))
        x.remove(y)
        if y in x:
            raise ValueError

    with raises(ValueError) as err:
        test()
    assert "Draw 1: [0, 0]" in err.value.__notes__
    assert "Draw 2: 0" in err.value.__notes__


def test_prints_labels_if_given_on_failure():
    @no_explain
    @given(st.data())
    def test(data):
        x = data.draw(st.lists(st.integers(0, 10), min_size=2), label="Some numbers")
        y = data.draw(st.sampled_from(x), label="A number")
        assert y in x
        x.remove(y)
        assert y not in x

    with raises(AssertionError) as err:
        test()
    assert "Draw 1 (Some numbers): [0, 0]" in err.value.__notes__
    assert "Draw 2 (A number): 0" in err.value.__notes__


def test_given_twice_is_same():
    @no_explain
    @given(st.data(), st.data())
    def test(data1, data2):
        data1.draw(st.integers())
        data2.draw(st.integers())
        raise ValueError

    with raises(ValueError) as err:
        test()
    assert "Draw 1: 0" in err.value.__notes__
    assert "Draw 2: 0" in err.value.__notes__


# `find` doesn't seem to be thread-safe, though I don't actually see why not
@pytest.mark.xfail(
    settings._current_profile == "threading", strict=False, reason="not thread-safe?"
)
def test_data_supports_find():
    data = find(st.data(), lambda data: data.draw(st.integers()) >= 10)
    assert data._conjecture_data.choices == (10,)


@pytest.mark.parametrize("f", ["filter", "map", "flatmap"])
def test_errors_when_normal_strategy_functions_are_used(f):
    with raises(InvalidArgument):
        getattr(st.data(), f)(lambda x: 1)


@pytest.mark.parametrize(
    "f, kwarg", [("filter", "condition"), ("map", "pack"), ("flatmap", "expand")]
)
def test_errors_when_normal_strategy_functions_are_used_with_keyword(f, kwarg):
    with raises(InvalidArgument):
        getattr(st.data(), f)(**{kwarg: lambda x: 1})


def test_nice_repr():
    assert repr(st.data()) == "data()"


@checks_deprecated_behaviour
@given(st.data())
def test_count_is_deprecated(data):
    data.draw(st.integers())
    assert data.count == 1


@checks_deprecated_behaviour
@given(st.data())
def test_conjecture_data_is_deprecated(data):
    assert data.conjecture_data is data._conjecture_data
