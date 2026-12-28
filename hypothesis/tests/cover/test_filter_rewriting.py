# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import collections
import datetime as dt
import decimal
import math
import operator
import re
import sys
from fractions import Fraction
from functools import partial, wraps
from sys import float_info

import pytest

from hypothesis import HealthCheck, given, settings, strategies as st
from hypothesis.errors import HypothesisWarning, Unsatisfiable
from hypothesis.internal.conjecture.providers import COLLECTION_DEFAULT_MAX_SIZE
from hypothesis.internal.filtering import max_len, min_len
from hypothesis.internal.floats import next_down, next_up, sign_aware_lte
from hypothesis.internal.reflection import get_pretty_function_description
from hypothesis.strategies._internal.collections import ListStrategy
from hypothesis.strategies._internal.core import data
from hypothesis.strategies._internal.datetime import (
    DatetimeStrategy,
    TimeStrategy,
    _timezones_kind,
)
from hypothesis.strategies._internal.lazy import LazyStrategy, unwrap_strategies
from hypothesis.strategies._internal.numbers import FloatStrategy, IntegersStrategy
from hypothesis.strategies._internal.strategies import FilteredStrategy, MappedStrategy
from hypothesis.strategies._internal.strings import BytesStrategy, TextStrategy

from tests.common.debug import (
    assert_all_examples,
    check_can_generate_examples,
    find_any,
)
from tests.common.utils import Why, fails_with, xfail_on_crosshair

A_FEW = 15  # speed up massively-parametrized tests


@pytest.mark.parametrize(
    "strategy, predicate, start, end",
    [
        # Finitude check
        (st.integers(1, 5), math.isfinite, 1, 5),
        # Integers with integer bounds
        (st.integers(1, 5), partial(operator.lt, 3), 4, 5),  # lambda x: 3 < x
        (st.integers(1, 5), partial(operator.le, 3), 3, 5),  # lambda x: 3 <= x
        (st.integers(1, 5), partial(operator.eq, 3), 3, 3),  # lambda x: 3 == x
        (st.integers(1, 5), partial(operator.ge, 3), 1, 3),  # lambda x: 3 >= x
        (st.integers(1, 5), partial(operator.gt, 3), 1, 2),  # lambda x: 3 > x
        # Integers with non-integer bounds
        (st.integers(1, 5), partial(operator.lt, 3.5), 4, 5),
        (st.integers(1, 5), partial(operator.le, 3.5), 4, 5),
        (st.integers(1, 5), partial(operator.ge, 3.5), 1, 3),
        (st.integers(1, 5), partial(operator.gt, 3.5), 1, 3),
        (st.integers(1, 5), partial(operator.lt, -math.inf), 1, 5),
        (st.integers(1, 5), partial(operator.gt, math.inf), 1, 5),
        # Integers with integral bounds of other types
        (st.integers(1, 5), partial(operator.lt, 3.0), 4, 5),
        (st.integers(1, 5), partial(operator.le, 3.0), 3, 5),
        (st.integers(1, 5), partial(operator.eq, 3.0), 3, 3),
        (st.integers(1, 5), partial(operator.ge, Fraction(3)), 1, 3),
        (st.integers(1, 5), partial(operator.gt, decimal.Decimal(3)), 1, 2),
        (st.integers(), lambda x: x >= 3.0, 3, None),
        (st.integers(), lambda x: x == 3.0, 3, 3),
        (st.integers(), lambda x: -2.0 <= x <= 2.0, -2, 2),
        # Integers with bounds too large to convert to a float
        (st.integers(1, 5), partial(operator.ge, 10**400), 1, 5),
        (st.integers(1, 5), partial(operator.lt, Fraction(-(10**400))), 1, 5),
        (st.integers(), partial(operator.le, 10**400), 10**400, None),
        # Integers with only one bound
        (st.integers(min_value=1), partial(operator.lt, 3), 4, None),
        (st.integers(min_value=1), partial(operator.le, 3), 3, None),
        (st.integers(max_value=5), partial(operator.ge, 3), None, 3),
        (st.integers(max_value=5), partial(operator.gt, 3), None, 2),
        # Unbounded integers
        (st.integers(), partial(operator.lt, 3), 4, None),
        (st.integers(), partial(operator.le, 3), 3, None),
        (st.integers(), partial(operator.eq, 3), 3, 3),
        (st.integers(), partial(operator.ge, 3), None, 3),
        (st.integers(), partial(operator.gt, 3), None, 2),
        # Simple lambdas
        (st.integers(), lambda x: x < 3, None, 2),
        (st.integers(), lambda x: x <= 3, None, 3),
        (st.integers(), lambda x: x == 3, 3, 3),
        (st.integers(), lambda x: x >= 3, 3, None),
        (st.integers(), lambda x: x > 3, 4, None),
        # Simple lambdas, reverse comparison
        (st.integers(), lambda x: 3 > x, None, 2),
        (st.integers(), lambda x: 3 >= x, None, 3),
        (st.integers(), lambda x: 3 == x, 3, 3),
        (st.integers(), lambda x: 3 <= x, 3, None),
        (st.integers(), lambda x: 3 < x, 4, None),
        # More complicated lambdas
        (st.integers(), lambda x: 0 < x < 5, 1, 4),
        (st.integers(), lambda x: 0 < x >= 1, 1, None),
        (st.integers(), lambda x: 1 > x <= 0, None, 0),
        (st.integers(), lambda x: x > 0 and x > 0, 1, None),
        (st.integers(), lambda x: x < 1 and x < 1, None, 0),
        (st.integers(), lambda x: x > 1 and x > 0, 2, None),
        (st.integers(), lambda x: x < 1 and x < 2, None, 0),
    ],
    ids=get_pretty_function_description,
)
@settings(max_examples=A_FEW)
@given(data=st.data())
def test_filter_rewriting_ints(data, strategy, predicate, start, end):
    s = strategy.filter(predicate)
    assert isinstance(s, LazyStrategy)
    assert isinstance(s.wrapped_strategy, IntegersStrategy)
    assert s.wrapped_strategy.start == start
    assert s.wrapped_strategy.end == end
    value = data.draw(s)
    assert predicate(value)


@pytest.mark.parametrize(
    "strategy, predicate, min_value, max_value",
    [
        # Floats with integer bounds
        (st.floats(1, 5), partial(operator.lt, 3), next_up(3.0), 5),  # 3 < x
        (st.floats(1, 5), partial(operator.le, 3), 3, 5),  # lambda x: 3 <= x
        (st.floats(1, 5), partial(operator.eq, 3), 3, 3),  # lambda x: 3 == x
        (st.floats(1, 5), partial(operator.ge, 3), 1, 3),  # lambda x: 3 >= x
        (st.floats(1, 5), partial(operator.gt, 3), 1, next_down(3.0)),  # 3 > x
        # Floats with non-integer bounds
        (st.floats(1, 5), partial(operator.lt, 3.5), next_up(3.5), 5),
        (st.floats(1, 5), partial(operator.le, 3.5), 3.5, 5),
        (st.floats(1, 5), partial(operator.ge, 3.5), 1, 3.5),
        (st.floats(1, 5), partial(operator.gt, 3.5), 1, next_down(3.5)),
        (st.floats(1, 5), partial(operator.lt, -math.inf), 1, 5),
        (st.floats(1, 5), partial(operator.gt, math.inf), 1, 5),
        # Floats with only one bound
        (st.floats(min_value=1), partial(operator.lt, 3), next_up(3.0), math.inf),
        (st.floats(min_value=1), partial(operator.le, 3), 3, math.inf),
        (st.floats(max_value=5), partial(operator.ge, 3), -math.inf, 3),
        (st.floats(max_value=5), partial(operator.gt, 3), -math.inf, next_down(3.0)),
        # Unbounded floats
        (st.floats(), partial(operator.lt, 3), next_up(3.0), math.inf),
        (st.floats(), partial(operator.le, 3), 3, math.inf),
        (st.floats(), partial(operator.eq, 3), 3, 3),
        (st.floats(), partial(operator.ge, 3), -math.inf, 3),
        (st.floats(), partial(operator.gt, 3), -math.inf, next_down(3.0)),
        # Simple lambdas
        (st.floats(), lambda x: x < 3, -math.inf, next_down(3.0)),
        (st.floats(), lambda x: x <= 3, -math.inf, 3),
        (st.floats(), lambda x: x == 3, 3, 3),
        (st.floats(), lambda x: x >= 3, 3, math.inf),
        (st.floats(), lambda x: x > 3, next_up(3.0), math.inf),
        # Simple lambdas, reverse comparison
        (st.floats(), lambda x: 3 > x, -math.inf, next_down(3.0)),
        (st.floats(), lambda x: 3 >= x, -math.inf, 3),
        (st.floats(), lambda x: 3 == x, 3, 3),
        (st.floats(), lambda x: 3 <= x, 3, math.inf),
        (st.floats(), lambda x: 3 < x, next_up(3.0), math.inf),
        # More complicated lambdas
        (st.floats(), lambda x: 0 < x < 5, next_up(0.0), next_down(5.0)),
        (st.floats(), lambda x: 0 < x >= 1, 1, math.inf),
        (st.floats(), lambda x: 1 > x <= 0, -math.inf, 0),
        (st.floats(), lambda x: x > 0 and x > 0, next_up(0.0), math.inf),
        (st.floats(), lambda x: x < 1 and x < 1, -math.inf, next_down(1.0)),
        (st.floats(), lambda x: x > 1 and x > 0, next_up(1.0), math.inf),
        (st.floats(), lambda x: x < 1 and x < 2, -math.inf, next_down(1.0)),
        # Specific named functions
        (st.floats(), math.isfinite, next_up(-math.inf), next_down(math.inf)),
    ],
    ids=get_pretty_function_description,
)
@settings(max_examples=A_FEW)
@given(data=st.data())
def test_filter_rewriting_floats(data, strategy, predicate, min_value, max_value):
    s = strategy.filter(predicate)
    assert isinstance(s, LazyStrategy)
    assert isinstance(s.wrapped_strategy, FloatStrategy)
    assert s.wrapped_strategy.min_value == min_value
    assert s.wrapped_strategy.max_value == max_value
    value = data.draw(s)
    assert predicate(value)


@pytest.mark.parametrize(
    "pred",
    [
        math.isinf,
        math.isnan,
        partial(operator.lt, 6),
        partial(operator.eq, Fraction(10, 3)),
        partial(operator.ge, 0),
        partial(operator.lt, math.inf),
        partial(operator.gt, -math.inf),
        partial(operator.le, 10**400),
        partial(operator.gt, Fraction(-(10**400))),
    ],
)
@pytest.mark.parametrize("s", [st.integers(1, 5), st.floats(1, 5)])
def test_rewrite_unsatisfiable_filter(s, pred):
    assert s.filter(pred).is_empty


@pytest.mark.parametrize(
    "pred",
    [
        partial(operator.eq, "numbers are never equal to strings"),
    ],
)
@pytest.mark.parametrize("s", [st.integers(1, 5), st.floats(1, 5)])
@fails_with(Unsatisfiable)
def test_erroring_rewrite_unsatisfiable_filter(s, pred):
    check_can_generate_examples(s.filter(pred))


@pytest.mark.parametrize(
    "strategy, predicate",
    [
        (st.floats(), math.isinf),
        (st.floats(0, math.inf), math.isinf),
        (st.floats(), math.isnan),
        (st.floats(min_value=math.inf), math.isinf),
        (st.floats(max_value=-math.inf), math.isinf),
    ],
)
@given(data=st.data())
def test_misc_sat_filter_rewrites(data, strategy, predicate):
    s = strategy.filter(predicate).wrapped_strategy
    assert not isinstance(s, FloatStrategy)
    value = data.draw(s)
    assert predicate(value)


@pytest.mark.parametrize(
    "strategy, predicate",
    [
        (st.floats(allow_infinity=False), math.isinf),
        (st.floats(0, math.inf), math.isnan),
        (st.floats(allow_nan=False), math.isnan),
        (st.floats(min_value=math.inf), math.isfinite),
        (st.floats(max_value=-math.inf), math.isfinite),
        (st.floats(min_value=math.inf), math.isnan),
        (st.floats(max_value=-math.inf), math.isnan),
    ],
)
@given(data=st.data())
def test_misc_unsat_filter_rewrites(data, strategy, predicate):
    assert strategy.filter(predicate).is_empty


@given(st.integers(0, 2).filter(partial(operator.ne, 1)))
def test_unhandled_operator(x):
    assert x in (0, 2)


def test_rewriting_does_not_compare_decimal_snan():
    s = st.integers(1, 5).filter(partial(operator.eq, decimal.Decimal("snan")))
    s.wrapped_strategy
    with pytest.raises(decimal.InvalidOperation):
        check_can_generate_examples(s)


@pytest.mark.parametrize("strategy", [st.integers(0, 1), st.floats(0, 1)], ids=repr)
def test_applying_noop_filter_returns_self(strategy):
    s = strategy.wrapped_strategy
    s2 = s.filter(partial(operator.le, -1)).filter(partial(operator.ge, 2))
    assert s is s2


def mod2(x):
    return x % 2


Y = 2**20


@pytest.mark.parametrize("s", [st.integers(1, 5), st.floats(1, 5)])
@given(
    data=st.data(),
    predicates=st.permutations(
        [
            partial(operator.lt, 1),
            partial(operator.le, 2),
            partial(operator.ge, 4),
            partial(operator.gt, 5),
            mod2,
            lambda x: x > 2 or x % 7,
            lambda x: 0 < x <= Y,
        ]
    ),
)
@settings(suppress_health_check=[HealthCheck.too_slow])
def test_rewrite_filter_chains_with_some_unhandled(data, predicates, s):
    # Set up our strategy
    for p in predicates:
        s = s.filter(p)

    # Whatever value we draw is in fact valid for these strategies
    value = data.draw(s)
    for p in predicates:
        assert p(value), f"{p=}, value={value}"

    # No matter the order of the filters, we get the same resulting structure
    unwrapped = s.wrapped_strategy
    assert isinstance(unwrapped, FilteredStrategy)
    assert isinstance(unwrapped.filtered_strategy, (IntegersStrategy, FloatStrategy))
    for pred in unwrapped.flat_conditions:
        assert pred is mod2 or pred.__name__ == "<lambda>"


class NotAFunction:
    def __call__(self, bar):
        return True


lambda_without_source = eval("lambda x: x > 2", {}, {})
assert get_pretty_function_description(lambda_without_source) == "lambda x: <unknown>"


@pytest.mark.parametrize(
    "start, end, predicate",
    [
        (1, 4, lambda x: 0 < x < 5 and x % 7),
        (0, 9, lambda x: 0 <= x < 10 and x % 3),
        (1, None, lambda x: 0 < x <= Y),
        (None, None, lambda x: x == x),
        (None, None, lambda x: 1 == 1),
        (None, None, lambda x: 1 <= 2),
        (None, None, lambda x: x != 0),
        (None, None, NotAFunction()),
        (None, None, lambda_without_source),
        (None, None, lambda x, y=2: x >= 0),
    ],
)
@given(data=st.data())
def test_rewriting_partially_understood_filters(data, start, end, predicate):
    s = st.integers().filter(predicate).wrapped_strategy

    assert isinstance(s, FilteredStrategy)
    assert isinstance(s.filtered_strategy, IntegersStrategy)
    assert s.filtered_strategy.start == start
    assert s.filtered_strategy.end == end
    assert s.flat_conditions == (predicate,)

    value = data.draw(s)
    assert predicate(value)


@pytest.mark.parametrize(
    "strategy",
    [
        st.text(),
        st.text(min_size=2),
        st.lists(st.none()),
        st.lists(st.none(), min_size=2),
    ],
)
@pytest.mark.parametrize(
    "predicate",
    [bool, len, tuple, list, lambda x: x],
    ids=get_pretty_function_description,
)
def test_sequence_filter_rewriting(strategy, predicate):
    s = unwrap_strategies(strategy)
    fs = s.filter(predicate)
    assert not isinstance(fs, FilteredStrategy)
    if s.min_size > 0:
        assert fs is s
    else:
        assert fs.min_size == 1


@pytest.mark.parametrize("method", [str.lower, str.title, str.upper])
def test_warns_on_suspicious_string_methods(method):
    s = unwrap_strategies(st.text())
    with pytest.warns(
        HypothesisWarning, match="this allows all nonempty strings!  Did you mean"
    ):
        fs = s.filter(method)
    assert fs.min_size == 1


@pytest.mark.parametrize("method", [str.isalnum])
def test_bumps_min_size_and_filters_for_content_str_methods(method):
    s = unwrap_strategies(st.text())
    fs = s.filter(method)
    assert fs.filtered_strategy.min_size == 1
    assert fs.flat_conditions == (method,)


# Should we deterministically check whether ascii or not or st.characters fine?
@pytest.mark.parametrize("al", [None, "cdef123", "cd12¥¦§©"])
@given(data())
def test_isidentifier_filter_properly_rewritten(al, data):
    if al is None:
        example = data.draw(st.text().filter(str.isidentifier))
    else:
        example = data.draw(st.text(alphabet=al).filter(str.isidentifier))
        assert set(example).issubset(al)
    assert example.isidentifier()


def test_isidentifer_filter_unsatisfiable():
    alphabet = "¥¦§©"
    assert not any(f"_{c}".isidentifier() for c in alphabet)
    fs = st.text(alphabet=alphabet).filter(str.isidentifier)
    with pytest.raises(Unsatisfiable):
        check_can_generate_examples(fs)


@pytest.mark.parametrize(
    "op, attr, value, expected",
    [
        (operator.lt, "min_value", -float_info.min / 2, 0),
        (operator.lt, "min_value", float_info.min / 2, float_info.min),
        (operator.gt, "max_value", float_info.min / 2, 0),
        (operator.gt, "max_value", -float_info.min / 2, -float_info.min),
    ],
)
def test_filter_floats_can_skip_subnormals(op, attr, value, expected):
    base = st.floats(allow_subnormal=False).filter(partial(op, value))
    assert getattr(base.wrapped_strategy, attr) == expected


@pytest.mark.parametrize(
    "strategy, predicate, start, end",
    [
        # text with integer bounds
        (st.text(min_size=1, max_size=5), partial(min_len, 3), 3, 5),
        (st.text(min_size=1, max_size=5), partial(max_len, 3), 1, 3),
        # text with only one bound
        (st.text(min_size=1), partial(min_len, 3), 3, None),
        (st.text(min_size=1), partial(max_len, 3), 1, 3),
        (st.text(max_size=5), partial(min_len, 3), 3, 5),
        (st.text(max_size=5), partial(max_len, 3), 0, 3),
        # Unbounded text
        (st.text(), partial(min_len, 3), 3, None),
        (st.text(), partial(max_len, 3), 0, 3),
    ],
    ids=get_pretty_function_description,
)
@settings(max_examples=A_FEW)
@given(data=st.data())
def test_filter_rewriting_text_partial_len(data, strategy, predicate, start, end):
    s = strategy.filter(predicate)

    assert isinstance(s, LazyStrategy)
    inner = unwrap_strategies(s)
    assert isinstance(inner, TextStrategy)
    assert inner.min_size == start
    assert inner.max_size == end
    value = data.draw(s)
    assert predicate(value)


@given(data=st.data())
def test_can_rewrite_multiple_length_filters_if_not_lambdas(data):
    # This is a key capability for efficient rewriting using the `annotated-types`
    # package, although unfortunately we can't do it for lambdas.
    s = (
        st.text(min_size=1, max_size=5)
        .filter(partial(min_len, 2))
        .filter(partial(max_len, 4))
    )
    assert isinstance(s, LazyStrategy)
    inner = unwrap_strategies(s)
    assert isinstance(inner, TextStrategy)
    assert inner.min_size == 2
    assert inner.max_size == 4
    value = data.draw(s)
    assert 2 <= len(value) <= 4


@pytest.mark.parametrize(
    "predicate, start, end",
    [
        # Simple lambdas
        (lambda x: len(x) < 3, 0, 2),
        (lambda x: len(x) <= 3, 0, 3),
        (lambda x: len(x) == 3, 3, 3),
        (lambda x: len(x) >= 3, 3, None),
        (lambda x: len(x) > 3, 4, None),
        # Simple lambdas, reverse comparison
        (lambda x: 3 > len(x), 0, 2),
        (lambda x: 3 >= len(x), 0, 3),
        (lambda x: 3 == len(x), 3, 3),
        (lambda x: 3 <= len(x), 3, None),
        (lambda x: 3 < len(x), 4, None),
        # More complicated lambdas
        (lambda x: 0 < len(x) < 5, 1, 4),
        (lambda x: 0 < len(x) >= 1, 1, None),
        (lambda x: 1 > len(x) <= 0, 0, 0),
        (lambda x: len(x) > 0 and len(x) > 0, 1, None),
        (lambda x: len(x) < 1 and len(x) < 1, 0, 0),
        (lambda x: len(x) > 1 and len(x) > 0, 2, None),
        (lambda x: len(x) < 1 and len(x) < 2, 0, 0),
    ],
    ids=get_pretty_function_description,
)
@pytest.mark.parametrize(
    "strategy",
    [
        st.text(),
        st.lists(st.integers()),
        st.lists(st.integers(), unique=True),
        st.lists(st.sampled_from([1, 2, 3])),
        st.binary(),
        st.sets(st.integers()),
        st.frozensets(st.integers()),
        st.dictionaries(st.integers(), st.none()),
        st.lists(st.integers(), unique_by=lambda x: x % 17).map(tuple),
    ],
    ids=get_pretty_function_description,
)
@settings(max_examples=A_FEW)
@given(data=st.data())
def test_filter_rewriting_text_lambda_len(data, strategy, predicate, start, end):
    s = strategy.filter(predicate)
    unwrapped_nofilter = unwrap_strategies(strategy)
    unwrapped = unwrap_strategies(s)

    if was_mapped := isinstance(unwrapped, MappedStrategy):
        unwrapped = unwrapped.mapped_strategy

    assert isinstance(unwrapped, FilteredStrategy), f"{unwrapped=} {type(unwrapped)=}"
    assert isinstance(
        unwrapped.filtered_strategy,
        type(unwrapped_nofilter.mapped_strategy if was_mapped else unwrapped_nofilter),
    )
    for pred in unwrapped.flat_conditions:
        assert pred.__name__ == "<lambda>"

    resized = unwrapped.filtered_strategy
    if isinstance(resized, MappedStrategy):
        # The predicate is for the mapped value, so we don't filter the list.
        resized = resized.mapped_strategy

    # binary() has a finite-but-effectively-infinite cap instead.
    if isinstance(unwrapped_nofilter, BytesStrategy) and end is None:
        end = COLLECTION_DEFAULT_MAX_SIZE

    assert resized.min_size == start
    assert resized.max_size == end
    value = data.draw(s)
    assert predicate(value)


class LowercaseKeyDict(dict):
    def __init__(self, items):
        super().__init__((str(k).lower(), v) for k, v in items)


class Pair(tuple):
    def __new__(cls, items):
        return super().__new__(cls, (items, items))


INTS = st.integers(0, 255)
BITS = st.integers(0, 1)
PAIRS = st.tuples(INTS, INTS)


@pytest.mark.parametrize(
    "strategy, min_size, max_size",
    [
        # The collection always has the same length as the list
        (st.lists(INTS).map(tuple), 2, 3),
        (st.lists(INTS).map(list), 2, 3),
        (st.lists(INTS).map(sorted), 2, 3),
        (st.lists(INTS).map(bytes), 2, 3),
        (st.lists(INTS).map(collections.deque), 2, 3),
        (st.lists(INTS, unique=True).map(set), 2, 3),
        (st.lists(INTS, unique=True).map(frozenset), 2, 3),
        (st.lists(INTS, unique=True).map(collections.Counter), 2, 3),
        (st.lists(PAIRS, unique_by=lambda kv: kv[0]).map(dict), 2, 3),
        (st.lists(PAIRS, unique_by=lambda kv: kv[0]).map(set), 2, 3),
        (st.dictionaries(INTS, INTS, dict_class=collections.OrderedDict), 2, 3),
        # The collection might be shorter than the list, if it drops duplicates
        (st.lists(INTS).map(set), 2, None),
        (st.lists(INTS).map(frozenset), 2, None),
        (st.lists(INTS).map(collections.Counter), 2, None),
        (st.lists(INTS, max_size=5).map(set), 2, 5),
        (st.lists(st.integers(), unique_by=lambda x: x % 17).map(set), 2, None),
        (st.lists(PAIRS).map(dict), 2, None),
        (st.lists(PAIRS, unique=True).map(dict), 2, None),
        (st.lists(PAIRS, unique_by=lambda kv: kv[1]).map(dict), 2, None),
        (st.dictionaries(st.text("aA"), INTS, dict_class=LowercaseKeyDict), 2, None),
        # We don't know how the length of the result relates to that of the list
        (st.lists(INTS).map(str), 0, None),
        (st.lists(INTS).map(Pair), 0, None),
        (st.lists(INTS).map(lambda x: x[::-1]), 0, None),
    ],
    ids=get_pretty_function_description,
)
def test_len_filter_on_mapped_lists_only_rewrites_implied_bounds(
    strategy, min_size, max_size
):
    s = unwrap_strategies(strategy.filter(lambda x: 2 <= len(x) <= 3))
    assert isinstance(s, FilteredStrategy)
    assert isinstance(s.filtered_strategy, MappedStrategy)
    inner = s.filtered_strategy.mapped_strategy
    assert isinstance(inner, ListStrategy)
    assert (inner.min_size, inner.max_size) == (min_size, max_size)
    find_any(s)


@pytest.mark.parametrize(
    "strategy, predicate",
    [
        (st.lists(BITS).map(str), lambda s: len(s) == 3),
        (st.lists(BITS).map(Pair), lambda s: len(s) == 2 and len(s[0]) > 2),
        (
            st.lists(BITS).map(collections.Counter),
            lambda c: len(c) == 1 and c.total() > 1,
        ),
        (st.lists(BITS).map(set), lambda s: len(s) == 1 and isinstance(s, set)),
        (st.lists(BITS).map(tuple), lambda t: len(t) == 2 and t == (0, 1)),
        (st.sets(BITS), lambda s: len(s) >= 1 and s <= {1, 2}),
        (st.dictionaries(BITS, BITS), lambda d: len(d) >= 1 and 1 in d.values()),
        (
            st.dictionaries(st.text("aA"), INTS, dict_class=LowercaseKeyDict),
            lambda d: len(d) == 1 and len(next(iter(d))) > 1,
        ),
    ],
    ids=get_pretty_function_description,
)
def test_len_filter_on_mapped_lists_applies_to_the_mapped_value(strategy, predicate):
    # The predicate is for the collection, so we can't use it to filter the list
    # which we map over - only to adjust the size of that list.
    find_any(strategy.filter(predicate))


def test_upper_bound_on_len_is_not_rewritten_if_packing_drops_duplicates():
    s = unwrap_strategies(st.lists(INTS).map(set).filter(lambda x: len(x) <= 2))
    inner = s.filtered_strategy.mapped_strategy
    assert (inner.min_size, inner.max_size) == (0, None)
    find_any(s, lambda x: len(x) == 2)


@pytest.mark.parametrize("pack", [set, frozenset, collections.Counter])
def test_nonempty_filter_is_rewritten_for_collections_which_drop_duplicates(pack):
    s = unwrap_strategies(st.lists(INTS).map(pack).filter(bool))
    assert s.filtered_strategy.mapped_strategy.min_size == 1
    assert_all_examples(s, bool)


two = 2


@pytest.mark.parametrize(
    "predicate, start, end",
    [
        # Simple lambdas
        (lambda x: len(x) < 3, 0, 2),
        (lambda x: len(x) <= 3, 0, 3),
        (lambda x: len(x) == 3, 3, 3),
        (lambda x: len(x) >= 3, 3, 3),  # input max element_count=3
        # Simple lambdas, reverse comparison
        (lambda x: 3 > len(x), 0, 2),
        (lambda x: 3 >= len(x), 0, 3),
        (lambda x: 3 == len(x), 3, 3),
        (lambda x: 3 <= len(x), 3, 3),  # input max element_count=3
        # More complicated lambdas
        (lambda x: 0 < len(x) < 5, 1, 3),  # input max element_count=3
        (lambda x: 0 < len(x) >= 1, 1, 3),  # input max element_count=3
        (lambda x: 1 > len(x) <= 0, 0, 0),
        (lambda x: len(x) > 0 and len(x) > 0, 1, 3),  # input max element_count=3
        (lambda x: len(x) < 1 and len(x) < 1, 0, 0),
        (lambda x: len(x) > 1 and len(x) > 0, 2, 3),  # input max element_count=3
        (lambda x: len(x) < 1 and len(x) < 2, 0, 0),
        # Comparisons involving one literal and one variable
        (lambda x: 1 <= len(x) <= two, 1, 3),
        (lambda x: two <= len(x) <= 4, 0, 3),
    ],
    ids=get_pretty_function_description,
)
@pytest.mark.parametrize(
    "strategy",
    [
        st.lists(st.sampled_from([1, 2, 3]), unique=True),
    ],
    ids=get_pretty_function_description,
)
@settings(max_examples=A_FEW)
@given(data=st.data())
def test_filter_rewriting_lambda_len_unique_elements(
    data, strategy, predicate, start, end
):
    s = strategy.filter(predicate)
    unwrapped = unwrap_strategies(s)
    assert isinstance(unwrapped, FilteredStrategy)
    assert isinstance(unwrapped.filtered_strategy, type(unwrap_strategies(strategy)))
    for pred in unwrapped.flat_conditions:
        assert pred.__name__ == "<lambda>"

    assert unwrapped.filtered_strategy.min_size == start
    assert unwrapped.filtered_strategy.max_size == end
    value = data.draw(s)
    assert predicate(value)


@pytest.mark.parametrize(
    "predicate",
    [
        (lambda x: len(x) < 3),
        (lambda x: len(x) > 5),
    ],
    ids=get_pretty_function_description,
)
def test_does_not_rewrite_unsatisfiable_len_filter(predicate):
    strategy = st.lists(st.none(), min_size=4, max_size=4).filter(predicate)
    with pytest.raises(Unsatisfiable):
        check_can_generate_examples(strategy)
    # Rewriting to nothing() would correctly express the constraint.  However
    # we don't want _only rewritable strategies_ to work in e.g. one_of, so:
    assert not strategy.is_empty


@pytest.mark.parametrize(
    "method", ["match", "search", "findall", "fullmatch", "finditer", "split"]
)
@pytest.mark.parametrize(
    "strategy, pattern",
    [
        (st.text(), "ab+c"),
        (st.text(), "a|b"),
        (st.text(alphabet="abcdef"), "ab+c"),
        (st.text(min_size=5, max_size=10), "ab+c"),
        (st.binary(), b"ab+c"),
        (st.binary(), b"a|b"),
        (st.binary(min_size=5, max_size=10), b"ab+c"),
    ],
    ids=repr,
)
@settings(max_examples=A_FEW)
@given(data=st.data())
def test_regex_filter_rewriting(data, strategy, pattern, method):
    # This would raise a HealthCheck without rewriting, so checking that
    # we can draw a valid value is sufficient.
    predicate = getattr(re.compile(pattern), method)
    s = strategy.filter(predicate)
    if method in ("finditer", "split"):
        msg = r"You applied re.compile\(.+?\).\w+ as a filter, but this allows"
        with pytest.warns(HypothesisWarning, match=msg):
            value = data.draw(s)
    else:
        value = data.draw(s)
    assert predicate(value)


@pytest.mark.parametrize(
    "strategy, pattern, flags",
    [
        (st.text(), "ab+c", re.MULTILINE),
        (st.text(), "(?i)ab+c", 0),
        (st.text(), "(?m)ab+c", 0),
        (st.text(), "ab+c # trailing comment", re.VERBOSE),
        (st.binary(), b"ab+c", re.MULTILINE),
        (st.binary(), b"(?i)ab+c", 0),
        (st.binary(), b"(?m)ab+c", 0),
        (st.binary(), b"ab+c # trailing comment", re.VERBOSE),
    ],
    ids=repr,
)
@given(data=st.data())
def test_regex_match_filter_rewriting_flags(data, strategy, pattern, flags):
    predicate = re.compile(pattern, flags).match
    value = data.draw(strategy.filter(predicate))
    assert predicate(value)


@fails_with(TypeError)
@given(st.text().filter(re.compile("abc").sub))
def test_error_on_method_which_requires_multiple_args(_):
    pass


def test_dates_filter_rewriting():
    today = dt.date.today()

    assert st.dates().filter(partial(operator.lt, dt.date.max)).is_empty
    assert st.dates().filter(partial(operator.gt, dt.date.min)).is_empty
    assert st.dates(min_value=today).filter(partial(operator.gt, today)).is_empty
    assert st.dates(max_value=today).filter(partial(operator.lt, today)).is_empty

    bare = unwrap_strategies(st.dates())
    assert bare.filter(partial(operator.ge, dt.date.max)) is bare
    assert bare.filter(partial(operator.le, dt.date.min)) is bare

    new = bare.filter(partial(operator.le, today))
    assert not new.is_empty
    assert new is not bare

    # datetime is a date subclass, but not comparable with dates - don't rewrite
    assert isinstance(
        bare.filter(partial(operator.ge, dt.datetime(2003, 1, 1))), FilteredStrategy
    )


def test_times_filter_rewriting():
    noon = dt.time(12)

    assert st.times().filter(partial(operator.lt, dt.time.max)).is_empty
    assert st.times().filter(partial(operator.gt, dt.time.min)).is_empty
    assert st.times(min_value=noon).filter(partial(operator.gt, noon)).is_empty
    assert st.times(max_value=noon).filter(partial(operator.lt, noon)).is_empty

    bare = unwrap_strategies(st.times())
    assert bare.filter(partial(operator.ge, dt.time.max)) is bare
    assert bare.filter(partial(operator.le, dt.time.min)) is bare

    new = unwrap_strategies(bare.filter(partial(operator.le, noon)))
    assert isinstance(new, TimeStrategy)
    assert (new.min_value, new.max_value) == (noon, dt.time.max)

    # We don't rewrite times which might be aware, or bounds which are,
    # or bounds which are not times at all
    aware = unwrap_strategies(st.times(timezones=st.just(dt.timezone.utc)))
    assert isinstance(aware.filter(partial(operator.ge, noon)), FilteredStrategy)
    aware_noon = dt.time(12, tzinfo=dt.timezone.utc)
    assert isinstance(bare.filter(partial(operator.ge, aware_noon)), FilteredStrategy)
    assert isinstance(bare.filter(partial(operator.ge, 3)), FilteredStrategy)


UTC_2000 = dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc)


class NoneOffsetTimezone(dt.tzinfo):
    # Datetimes with this tzinfo compare as naive.
    def utcoffset(self, value):
        return None

    def tzname(self, value):
        return "?"

    def dst(self, value):
        return None


class RaisingOffsetTimezone(NoneOffsetTimezone):
    def utcoffset(self, value):
        raise ValueError("this tzinfo has no idea what the offset is")


def test_datetimes_filter_rewriting():
    x = dt.datetime(2003, 1, 1)

    assert st.datetimes().filter(partial(operator.lt, dt.datetime.max)).is_empty
    assert st.datetimes().filter(partial(operator.gt, dt.datetime.min)).is_empty
    assert st.datetimes(min_value=x).filter(partial(operator.gt, x)).is_empty
    assert st.datetimes(max_value=x).filter(partial(operator.lt, x)).is_empty

    bare = unwrap_strategies(st.datetimes())
    assert bare.filter(partial(operator.ge, dt.datetime.max)) is bare
    assert bare.filter(partial(operator.le, dt.datetime.min)) is bare

    # Mixed naive/aware comparisons raise TypeError at draw time, so we don't
    # rewrite a naive bound unless the values are always naive, and vice-versa.
    aware_vals = unwrap_strategies(st.datetimes(timezones=st.just(dt.timezone.utc)))
    for strat, bound in [(aware_vals, x), (bare, x.replace(tzinfo=dt.timezone.utc))]:
        out = strat.filter(partial(operator.ge, bound))
        assert isinstance(out, FilteredStrategy)
        assert out.filtered_strategy is strat

    # Nor do we rewrite when a naive-mode strategy has its own wall-clock
    # bounds, which an aware-bounds strategy could not also enforce,
    walled = unwrap_strategies(
        st.datetimes(max_value=x, timezones=st.just(dt.timezone.utc))
    )
    assert isinstance(walled.filter(partial(operator.ge, UTC_2000)), FilteredStrategy)
    # or when the values are aware but the bound compares as naive,
    pseudo_naive = dt.datetime(2000, 1, 1, tzinfo=NoneOffsetTimezone())
    assert isinstance(bare.filter(partial(operator.ge, pseudo_naive)), FilteredStrategy)
    # or the bound's utcoffset() raises,
    raising = dt.datetime(2000, 1, 1, tzinfo=RaisingOffsetTimezone())
    assert isinstance(bare.filter(partial(operator.ge, raising)), FilteredStrategy)
    # or the bound isn't a datetime at all.
    assert isinstance(bare.filter(partial(operator.ge, "2003")), FilteredStrategy)


@pytest.mark.parametrize(
    "strategy, predicate, min_value, max_value",
    [
        (
            st.times(),
            partial(operator.lt, dt.time(12)),
            dt.time(12, 0, 0, 1),
            dt.time.max,
        ),
        (st.times(), partial(operator.le, dt.time(12)), dt.time(12), dt.time.max),
        (st.times(), partial(operator.eq, dt.time(12)), dt.time(12), dt.time(12)),
        (st.times(), partial(operator.ge, dt.time(12)), dt.time.min, dt.time(12)),
        (
            st.times(),
            partial(operator.gt, dt.time(12)),
            dt.time.min,
            dt.time(11, 59, 59, 999999),
        ),
        (
            st.datetimes(),
            partial(operator.lt, dt.datetime(2003, 1, 1)),
            dt.datetime(2003, 1, 1, 0, 0, 0, 1),
            dt.datetime.max,
        ),
        (
            st.datetimes(),
            partial(operator.le, dt.datetime(2003, 1, 1)),
            dt.datetime(2003, 1, 1),
            dt.datetime.max,
        ),
        (
            st.datetimes(),
            partial(operator.eq, dt.datetime(2003, 1, 1)),
            dt.datetime(2003, 1, 1),
            dt.datetime(2003, 1, 1),
        ),
        (
            st.datetimes(),
            partial(operator.ge, dt.datetime(2003, 1, 1)),
            dt.datetime.min,
            dt.datetime(2003, 1, 1),
        ),
        (
            st.datetimes(),
            partial(operator.gt, dt.datetime(2003, 1, 1)),
            dt.datetime.min,
            dt.datetime(2002, 12, 31, 23, 59, 59, 999999),
        ),
    ],
    ids=get_pretty_function_description,
)
@settings(max_examples=A_FEW)
@given(data=st.data())
def test_time_and_datetime_filter_rewriting(
    data, strategy, predicate, min_value, max_value
):
    s = unwrap_strategies(strategy.filter(predicate))
    assert isinstance(s, (TimeStrategy, DatetimeStrategy))
    assert (s.min_value, s.max_value) == (min_value, max_value)
    value = data.draw(s)
    assert predicate(value)


def test_aware_datetimes_filter_rewriting_narrows_bounds():
    s = unwrap_strategies(st.datetimes(timezones=st.just(dt.timezone.utc)))
    out = s.filter(partial(operator.le, UTC_2000))
    # An aware comparison filter is rewritten into aware bounds, which the
    # strategy enforces exactly.
    assert isinstance(out, DatetimeStrategy)
    assert (out.min_value, out.max_value) == (UTC_2000, None)
    # A filter which does not tighten those bounds is a no-op,
    assert out.filter(partial(operator.le, UTC_2000 - dt.timedelta(days=1))) is out
    # while a tighter filter narrows them.
    tighter = out.filter(partial(operator.le, UTC_2000 + dt.timedelta(days=1)))
    assert tighter.min_value == UTC_2000 + dt.timedelta(days=1)
    upper = s.filter(partial(operator.ge, UTC_2000)).filter(
        partial(operator.ge, UTC_2000 - dt.timedelta(days=1))
    )
    assert upper.max_value == UTC_2000 - dt.timedelta(days=1)
    # Equality pins the instant, but is false of ambiguous or imaginary times
    # in other timezones, so we also retain the predicate.
    pinned = s.filter(partial(operator.eq, UTC_2000))
    assert isinstance(pinned, FilteredStrategy)
    pinned = pinned.filtered_strategy
    assert (pinned.min_value, pinned.max_value) == (UTC_2000, UTC_2000)


def test_aware_datetimes_strict_filters_narrow_and_retain_the_predicate():
    s = unwrap_strategies(st.datetimes(timezones=st.just(dt.timezone.utc)))
    # A strict filter narrows to the closed interval of satisfying instants
    # and keeps the predicate, which then rejects at most the boundary
    # instant in each timezone.  This works even at instants whose
    # neighbours are unrepresentable in the bound's own (or any) timezone:
    max_utc = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    out = s.filter(partial(operator.lt, max_utc))
    assert isinstance(out, FilteredStrategy)
    assert out.filtered_strategy.min_value == max_utc
    assert out.flat_conditions[0].args[0] == max_utc
    # including when the strict bound does not tighten the closed interval.
    at_min = s.filter(partial(operator.ge, UTC_2000))
    strict = at_min.filter(partial(operator.gt, UTC_2000))
    assert isinstance(strict, FilteredStrategy)
    assert strict.filtered_strategy is at_min


def test_aware_datetimes_filter_rewriting_contradictions_are_empty():
    s = st.datetimes(timezones=st.just(dt.timezone.utc))
    assert (
        s.filter(partial(operator.lt, UTC_2000))
        .filter(partial(operator.gt, UTC_2000))
        .is_empty
    )
    early = st.datetimes(max_value=dt.datetime(1990, 1, 1, tzinfo=dt.timezone.utc))
    assert early.filter(partial(operator.le, UTC_2000)).is_empty
    late = st.datetimes(min_value=dt.datetime(2010, 1, 1, tzinfo=dt.timezone.utc))
    assert late.filter(partial(operator.ge, UTC_2000)).is_empty
    # A strict filter at the single remaining instant is also provably empty.
    pinned = st.datetimes(min_value=UTC_2000, max_value=UTC_2000)
    assert pinned.filter(partial(operator.lt, UTC_2000)).is_empty
    assert pinned.filter(partial(operator.gt, UTC_2000)).is_empty


@settings(max_examples=A_FEW)
@given(
    st.datetimes(timezones=st.just(dt.timezone(dt.timedelta(hours=-5))))
    .filter(partial(operator.le, UTC_2000))
    .filter(partial(operator.le, UTC_2000 - dt.timedelta(days=1)))
    .filter(partial(operator.lt, UTC_2000))
    .filter(partial(operator.ge, UTC_2000 + dt.timedelta(hours=1)))
    .filter(partial(operator.ge, UTC_2000 + dt.timedelta(days=1)))
    .filter(partial(operator.gt, UTC_2000 + dt.timedelta(hours=1)))
)
def test_aware_datetimes_filter_rewriting_is_exact_for_fixed_offsets(value):
    # A one-hour window in twenty millennia would fail the filter_too_much
    # health check without rewriting.  The looser filters have no further
    # effect, and the strict ones exclude the endpoints.
    assert UTC_2000 < value < UTC_2000 + dt.timedelta(hours=1)


@settings(max_examples=A_FEW)
@given(
    st.datetimes(timezones=st.just(dt.timezone.utc)).filter(
        partial(operator.ge, UTC_2000)
    )
)
def test_aware_datetimes_filter_rewriting_upper_bound_only(value):
    assert value <= UTC_2000


def test_timezones_strategy_classification():
    utc = dt.timezone.utc
    assert _timezones_kind(st.none()) == "none"
    assert _timezones_kind(st.none() | st.none()) == "none"
    assert _timezones_kind(st.none().filter(lambda x: True)) == "none"
    assert _timezones_kind(st.just(utc)) == "aware"
    assert _timezones_kind(st.sampled_from([utc, dt.timezone.min])) == "aware"
    assert _timezones_kind(st.sampled_from([None, utc])) == "unknown"
    assert _timezones_kind(st.none() | st.just(utc)) == "unknown"
    assert _timezones_kind(st.none().map(lambda x: x)) == "unknown"
    assert _timezones_kind(st.just("not a tzinfo")) == "unknown"
    assert _timezones_kind(st.timezones()) == "aware"
    assert _timezones_kind(st.timezones(no_cache=True)) == "aware"
    assert _timezones_kind(st.timezones().filter(lambda x: True)) == "aware"
    # timezones() is a one_of() strategy, on systems with leap-second timezones
    one_of_aware = st.just(utc) | st.timezones()
    assert _timezones_kind(one_of_aware.filter(lambda x: True)) == "aware"
    assert _timezones_kind(st.timezones().map(str)) == "unknown"
    assert _timezones_kind(st.none() | st.timezones()) == "unknown"


@fails_with(ValueError)
@given(
    st.datetimes(timezones=st.just(NoneOffsetTimezone())).filter(
        partial(operator.ge, UTC_2000)
    )
)
def test_rewritten_aware_bound_with_offsetless_timezone_errors_at_draw_time(value):
    # The bound is aware and the timezones strategy generates tzinfo instances,
    # so we rewrite - and then converting the bound into this offset-less
    # timezone fails loudly at draw time.
    pass


@fails_with(ValueError)
@given(
    st.datetimes(timezones=st.just(RaisingOffsetTimezone())).filter(
        partial(operator.ge, UTC_2000)
    )
)
def test_rewritten_aware_bound_with_raising_timezone_errors_at_draw_time(value):
    pass


@fails_with(TypeError)
@given(st.dates().filter(partial(operator.ge, dt.datetime(2003, 1, 1))))
def test_dates_filter_with_datetime_bound_errors_at_draw_time(value):
    pass


@fails_with(TypeError)
@given(st.datetimes().filter(partial(operator.ge, UTC_2000)))
def test_naive_datetimes_with_aware_bound_error_at_draw_time(value):
    pass


@fails_with(TypeError)
@given(
    st.datetimes(timezones=st.just(dt.timezone.utc)).filter(
        partial(operator.ge, dt.datetime(2000, 1, 1))
    )
)
def test_aware_datetimes_with_naive_bound_error_at_draw_time(value):
    pass


@fails_with(TypeError)
@given(
    st.datetimes(min_value=UTC_2000, timezones=st.just(dt.timezone.utc)).filter(
        partial(operator.ge, dt.datetime(2000, 6, 1))
    )
)
def test_aware_mode_datetimes_with_naive_bound_error_at_draw_time(value):
    pass


def test_aware_bound_is_not_rewritten_if_values_might_be_naive():
    # Promoting to aware bounds would make drawing a None timezone an error
    # about bounds which the user never passed, instead of a rejected draw.
    mixed = unwrap_strategies(
        st.datetimes(timezones=st.none() | st.just(dt.timezone.utc))
    )
    s = mixed.filter(partial(operator.eq, UTC_2000))
    assert isinstance(s, FilteredStrategy)
    assert s.filtered_strategy is mixed


@pytest.mark.skipif(
    sys.version_info[:2] < (3, 14), reason="functools.Placeholder is new in 3.14"
)
def test_partial_placeholder():
    from functools import Placeholder

    assert st.integers(0, 5).filter(partial(operator.gt, Placeholder, 5)).is_empty

    s = unwrap_strategies(
        st.integers(-5, 5).filter(partial(operator.lt, Placeholder, 3))
    )
    assert (s.start, s.end) == (-5, 2)

    s = unwrap_strategies(
        st.integers(-5, 5).filter(partial(operator.le, Placeholder, 3))
    )
    assert (s.start, s.end) == (-5, 3)

    s = unwrap_strategies(
        st.integers(-5, 5).filter(partial(operator.gt, Placeholder, 3))
    )
    assert (s.start, s.end) == (4, 5)

    s = unwrap_strategies(
        st.integers(-5, 5).filter(partial(operator.ge, Placeholder, 3))
    )
    assert (s.start, s.end) == (3, 5)

    s = unwrap_strategies(
        st.integers(-5, 5).filter(partial(operator.eq, Placeholder, 3))
    )
    assert (s.start, s.end) == (3, 3)


@pytest.mark.parametrize(
    "base, method",
    [
        (st.text(" a"), str.split),
        (st.text(" a"), str.rsplit),
        (st.binary(), bytes.split),
        (st.binary(), bytes.rsplit),
    ],
)
def test_filter_by_split_excludes_whitespace_only_strings(base, method):
    assert_all_examples(base.filter(method), method)


@pytest.mark.parametrize(
    "base, pattern", [(st.text(), re.compile("a")), (st.binary(), re.compile(b"a"))]
)
def test_filter_by_pattern_split_allows_empty_string(base, pattern):
    # Splitting always returns at least one substring, i.e. a non-empty list.
    assert pattern.split(pattern.pattern[:0])
    with pytest.warns(HypothesisWarning, match="allows any string at all"):
        find_any(base.filter(pattern.split), lambda x: not x)


@pytest.mark.parametrize(
    "base, method", [(st.text(), str.isascii), (st.binary(), bytes.isascii)]
)
def test_filter_by_isascii_allows_empty_string(base, method):
    find_any(base.filter(method), lambda x: not x)


def is_negative_zero(x):
    return x == 0 and math.copysign(1, x) < 0


def is_positive_zero(x):
    return x == 0 and math.copysign(1, x) > 0


def test_float_filter_rewriting_respects_sign_of_zero_bounds():
    s = st.floats(min_value=0.0).filter(lambda x: -0.0 <= x <= 1)
    assert_all_examples(s, lambda x: not is_negative_zero(x))
    s = st.floats(max_value=-0.0).filter(lambda x: -1 <= x <= 0.0)
    assert_all_examples(s, lambda x: not is_positive_zero(x))


def test_float_filter_rewriting_treats_zeros_as_equal():
    find_any(st.floats().filter(lambda x: x >= 0), is_negative_zero)
    find_any(st.floats().filter(lambda x: x <= -0.0), is_positive_zero)
    assert_all_examples(st.floats().filter(lambda x: x > -0.0), lambda x: x != 0)
    assert_all_examples(st.floats().filter(lambda x: x < 0.0), lambda x: x != 0)


@pytest.mark.parametrize(
    "strategy",
    [
        st.binary(max_size=0),
        st.binary().filter(lambda b: len(b) == 0),
        st.text().filter(lambda s: len(s) == 0),
        st.lists(st.none()).filter(lambda ls: len(ls) == 0),
    ],
    ids=repr,
)
@pytest.mark.parametrize("pred", [bool, len, lambda x: x], ids=["bool", "len", "id"])
def test_nonempty_filter_on_always_empty_collection_is_unsatisfiable(strategy, pred):
    with pytest.raises(Unsatisfiable):
        check_can_generate_examples(strategy.filter(pred))


@pytest.mark.parametrize(
    "strategy",
    [
        st.lists(st.none(), max_size=1),
        st.lists(st.none(), max_size=2),
        st.lists(st.booleans(), unique=True),
        st.sets(st.sampled_from("ab")),
        st.dictionaries(st.booleans(), st.none()),
        st.text(max_size=2),
        st.binary(max_size=2),
    ],
    ids=repr,
)
@pytest.mark.parametrize("pred", [bool, len, lambda x: x], ids=["bool", "len", "id"])
def test_nonempty_filter_on_small_collections(strategy, pred):
    s = strategy.filter(pred)
    assert_all_examples(s, lambda x: 1 <= len(x) <= 2)
    find_any(s, lambda x: len(x) == 1)


@pytest.mark.parametrize(
    "predicate, min_value, max_value",
    [
        # Bounds that round down to float
        (partial(operator.le, decimal.Decimal("0.3")), next_up(0.3), math.inf),
        (partial(operator.lt, decimal.Decimal("0.3")), next_up(0.3), math.inf),
        (partial(operator.ge, decimal.Decimal("0.3")), -math.inf, 0.3),
        (partial(operator.gt, decimal.Decimal("0.3")), -math.inf, 0.3),
        (partial(operator.le, Fraction(1, 3)), next_up(1 / 3), math.inf),
        (partial(operator.ge, Fraction(1, 3)), -math.inf, 1 / 3),
        (partial(operator.le, 2**53 + 1), float(2**53 + 2), math.inf),
        (partial(operator.ge, 2**53 + 1), -math.inf, float(2**53)),
        # Bounds that round up to float
        (partial(operator.le, decimal.Decimal("0.1")), 0.1, math.inf),
        (partial(operator.lt, decimal.Decimal("0.1")), 0.1, math.inf),
        (partial(operator.ge, decimal.Decimal("0.1")), -math.inf, next_down(0.1)),
        (partial(operator.gt, decimal.Decimal("0.1")), -math.inf, next_down(0.1)),
        (partial(operator.le, 2**53 + 3), float(2**53 + 4), math.inf),
        (partial(operator.ge, 2**53 + 3), -math.inf, float(2**53 + 2)),
        # Subnormal-underflowing bounds
        (partial(operator.le, Fraction(1, 10**400)), next_up(0.0), math.inf),
        (partial(operator.ge, Fraction(1, 10**400)), -math.inf, 0.0),
        (partial(operator.le, Fraction(-1, 10**400)), -0.0, math.inf),
        (partial(operator.ge, Fraction(-1, 10**400)), -math.inf, next_down(-0.0)),
        # Bounds larger than sys.float_info.max
        (partial(operator.le, 10**400), math.inf, math.inf),
        (partial(operator.lt, 10**400), math.inf, math.inf),
        (partial(operator.ge, 10**400), -math.inf, float_info.max),
        (partial(operator.gt, 10**400), -math.inf, float_info.max),
        (partial(operator.le, -(10**400)), -float_info.max, math.inf),
        (partial(operator.ge, -(10**400)), -math.inf, -math.inf),
        # Infinite bounds still exclude NaN
        (partial(operator.le, -math.inf), -math.inf, math.inf),
        (partial(operator.ge, math.inf), -math.inf, math.inf),
        (lambda x: x >= -1e309, -math.inf, math.inf),
        (lambda x: x <= 1e309, -math.inf, math.inf),
    ],
    ids=get_pretty_function_description,
)
def test_float_filter_rewriting_non_float_and_infinite_bounds(
    predicate, min_value, max_value
):
    s = unwrap_strategies(st.floats().filter(predicate))
    assert isinstance(s, FloatStrategy)
    assert s.min_value == min_value
    assert s.max_value == max_value
    assert not s.allow_nan
    assert predicate(min_value)
    assert predicate(max_value)
    if math.isfinite(min_value) or min_value == math.inf:
        prev = next_down(-0.0 if min_value == 0 else min_value)
        if not math.isnan(prev):
            assert not predicate(prev)
    if math.isfinite(max_value) or max_value == -math.inf:
        nxt = next_up(0.0 if max_value == 0 else max_value)
        if not math.isnan(nxt):
            assert not predicate(nxt)
    assert_all_examples(s, predicate)


def test_int_filter_rewriting_large_bounds_do_not_overflow():
    big = 10**400
    s_min = unwrap_strategies(st.integers().filter(partial(operator.le, big)))
    assert isinstance(s_min, IntegersStrategy)
    assert (s_min.start, s_min.end) == (big, None)

    s_max = unwrap_strategies(st.integers().filter(partial(operator.ge, -big)))
    assert isinstance(s_max, IntegersStrategy)
    assert (s_max.start, s_max.end) == (None, -big)

    s_inf = unwrap_strategies(st.integers().filter(lambda x: x >= -1e309))
    assert isinstance(s_inf, IntegersStrategy)
    assert (s_inf.start, s_inf.end) == (None, None)


def test_float_filter_rewriting_strict_infinite_bounds_are_empty():
    assert st.floats().filter(partial(operator.lt, math.inf)).is_empty
    assert st.floats().filter(partial(operator.gt, -math.inf)).is_empty
    assert (
        st.floats().filter(partial(operator.lt, decimal.Decimal("Infinity"))).is_empty
    )
    assert (
        st.floats().filter(partial(operator.gt, decimal.Decimal("-Infinity"))).is_empty
    )


INEXACT_BOUNDS = st.one_of(
    st.integers(),
    st.integers(-10, 10).map(lambda n: 2**53 + n),
    st.integers(-10, 10).map(lambda n: -(2**53) + n),
    st.sampled_from([10**400, -(10**400), 2**1024, -(2**1024)]),
    st.floats(allow_nan=False),
    st.fractions(),
    st.decimals(allow_nan=False),
    st.sampled_from(["1e-400", "-1e-400", "1e999", "-1e999", "0.1", "-0.1"]).map(
        decimal.Decimal
    ),
)
COMPARISONS = st.sampled_from(
    [operator.lt, operator.le, operator.eq, operator.ge, operator.gt]
)


def permits(strategy, value):
    if isinstance(strategy, FloatStrategy):
        return sign_aware_lte(strategy.min_value, value) and sign_aware_lte(
            value, strategy.max_value
        )
    if isinstance(strategy, IntegersStrategy):
        return (strategy.start is None or strategy.start <= value) and (
            strategy.end is None or value <= strategy.end
        )
    assert strategy.is_empty
    return False


# https://github.com/pschanely/hypothesis-crosshair/issues/57
@xfail_on_crosshair(Why.other, strict=False)
@given(st.data(), INEXACT_BOUNDS, COMPARISONS)
def test_numeric_filter_rewriting_is_exact_for_any_bound(data, bound, op):
    # The rewritten strategy must only generate values which satisfy the
    # predicate, and must be able to generate those nearest to the bound.
    pred = partial(op, bound)
    try:
        nearest = float(bound)
    except OverflowError:
        nearest = math.inf if bound > 0 else -math.inf
    floats = [next_down(next_down(nearest)), next_down(nearest), nearest]
    floats += [next_up(nearest), next_up(next_up(nearest)), 0.0, -0.0]
    ints = [int(nearest) + n for n in (-1, 0, 1)] if math.isfinite(nearest) else []
    for base, values in [(st.floats(), floats), (st.integers(), ints)]:
        s = base.filter(pred)
        if not s.is_empty:
            assert pred(data.draw(s))
        for value in values:
            assert permits(s.wrapped_strategy, value) == pred(value)


@pytest.mark.parametrize(
    "strategy, pattern",
    [
        (st.text("0123456789abcdef", min_size=32, max_size=32), "[0-9a-f]{2,}"),
        (st.text(min_size=10, max_size=10), r"\S.*"),
        (st.text(min_size=20), r"\S.*"),
        (st.binary(min_size=8, max_size=8), rb"[^\0]"),
    ],
    ids=repr,
)
@pytest.mark.parametrize("method", ["match", "search"])
def test_can_filter_sized_strings_by_permissive_pattern(strategy, pattern, method):
    # this would fail a health check if we only used from_regex()
    predicate = getattr(re.compile(pattern), method)
    assert_all_examples(strategy.filter(predicate), predicate)


def negate(predicate):
    @wraps(predicate)
    def inner(x):
        return not predicate(x)

    return inner


def is_large(x):
    return x > 100


@negate
def is_not_large(x):
    return x > 100


def register(predicate):
    return predicate


@register
def is_in_small_range(x):
    return 1000 <= x <= 1010


def test_rewrites_filters_by_functions_with_a_transparent_decorator():
    assert_all_examples(st.integers().filter(is_in_small_range), is_in_small_range)


@pytest.mark.parametrize("predicate", [negate(is_large), is_not_large])
@pytest.mark.parametrize("strategy", [st.integers(), st.floats()])
def test_does_not_rewrite_filters_by_wrapped_functions(strategy, predicate):
    assert_all_examples(strategy.filter(predicate), lambda x: not x > 100)
