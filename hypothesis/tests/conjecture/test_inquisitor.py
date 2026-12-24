# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import traceback
from dataclasses import dataclass

import pytest

from hypothesis import Phase, given, settings, strategies as st

from tests.common.debug import minimal
from tests.common.utils import fails_with


def fails_with_output(expected):
    def _inner(f):
        def _new():
            with pytest.raises(AssertionError) as err:
                f()

            if not hasattr(err.value, "__notes__"):
                traceback.print_exception(err.value)
                raise Exception(
                    "err.value does not have __notes__, something has gone "
                    "deeply wrong in the internals"
                )

            got = "\n".join(err.value.__notes__).strip() + "\n"
            assert got == expected.strip() + "\n"

        return _new

    return _inner


@fails_with_output("""
Failing test case: test_inquisitor_comments_basic_fail_if_either(
    # The test always failed when commented parts were varied together.
    a=False,  # or any other generated value
    b=True,
    c=[],  # or any other generated value
    d=True,
    e=False,  # or any other generated value
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.booleans(), st.booleans(), st.lists(st.none()), st.booleans(), st.booleans())
def test_inquisitor_comments_basic_fail_if_either(a, b, c, d, e):
    assert not (b and d)


@fails_with_output("""
Failing test case: test_inquisitor_comments_basic_fail_if_not_all(
    # The test sometimes passed when commented parts were varied together.
    a='',  # or any other generated value
    b='',  # or any other generated value
    c='',  # or any other generated value
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.text(), st.text(), st.text())
def test_inquisitor_comments_basic_fail_if_not_all(a, b, c):
    condition = a and b and c
    assert condition


@fails_with_output("""
Failing test case: test_inquisitor_no_together_comment_if_single_argument(
    a='',
    b='',  # or any other generated value
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.text(), st.text())
def test_inquisitor_no_together_comment_if_single_argument(a, b):
    assert a


@fails_with_output("""
Failing test case: test_inquisitor_skips_arguments_that_cannot_vary(
    a='fixed',
    b=100,
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.just("fixed"), st.integers())
def test_inquisitor_skips_arguments_that_cannot_vary(a, b):
    # A just() draw makes no choices at all, so the explain phase must not
    # claim its value could have been "any other generated value".
    assert b < 100


@st.composite
def ints_with_forced_draw(draw):
    data = draw(st.data())
    n = draw(st.integers())
    data._conjecture_data.draw_boolean(forced=True)
    return n


@fails_with_output("""
Failing test case: test_inquisitor_doesnt_break_on_varying_forced_nodes(
    n1=100,
    n2=0,  # or any other generated value
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.integers(), ints_with_forced_draw())
def test_inquisitor_doesnt_break_on_varying_forced_nodes(n1, n2):
    assert n1 < 100


@fails_with(ZeroDivisionError)
@settings(database=None)
@given(start_date=st.datetimes(), data=st.data())
def test_issue_3755_regression(start_date, data):
    data.draw(st.datetimes(min_value=start_date))
    raise ZeroDivisionError


@fails_with_output("""
Failing test case: test_inquisitor_no_misleading_comment_for_eq_args(
    n1=0,
    n2=1,
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.integers(), st.integers())
def test_inquisitor_no_misleading_comment_for_eq_args(n1, n2):
    # Neither argument can vary freely: each one's "passing" value is the
    # other's current value. Random sampling alone almost never finds this,
    # so we explicitly try borrowing values from sibling slices.
    assert n1 == n2


# Tests for sub-argument explanations


class MyClass:
    def __init__(self, x, y):
        self.x = x
        self.y = y


@fails_with_output("""
Failing test case: test_inquisitor_builds_subargs(
    obj=MyClass(
        0,  # or any other generated value
        True,
    ),
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.builds(MyClass, st.integers(), st.booleans()))
def test_inquisitor_builds_subargs(obj):
    assert not obj.y


@fails_with_output("""
Failing test case: test_inquisitor_builds_kwargs_subargs(
    obj=MyClass(
        x=0,  # or any other generated value
        y=True,
    ),
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.builds(MyClass, x=st.integers(), y=st.booleans()))
def test_inquisitor_builds_kwargs_subargs(obj):
    assert not obj.y


@fails_with_output("""
Failing test case: test_inquisitor_tuple_subargs(
    t=(
        0,  # or any other generated value
        True,
    ),
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.tuples(st.integers(), st.booleans()))
def test_inquisitor_tuple_subargs(t):
    assert not t[1]


@fails_with_output("""
Failing test case: test_inquisitor_fixeddict_subargs(
    d={
        'x': 0,  # or any other generated value
        'y': True,
    },
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.fixed_dictionaries({"x": st.integers(), "y": st.booleans()}))
def test_inquisitor_fixeddict_subargs(d):
    assert not d["y"]


@fails_with_output("""
Failing test case: test_inquisitor_tuple_multiple_varying(
    # The test always failed when commented parts were varied together.
    t=(
        0,  # or any other generated value
        '',  # or any other generated value
        True,
    ),
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.tuples(st.integers(), st.text(), st.booleans()))
def test_inquisitor_tuple_multiple_varying(t):
    # Multiple sub-arguments can vary, and get a "together" comment too.
    assert not t[2]


@fails_with_output("""
Failing test case: test_inquisitor_skip_subset_slices(
    obj=MyClass(
        (0, False),  # or any other generated value
        y=False,
    ),
)
""")
@settings(print_blob=False, derandomize=True)
@given(st.builds(MyClass, st.tuples(st.integers(), st.booleans()), y=st.booleans()))
def test_inquisitor_skip_subset_slices(obj):
    # The tuple can vary freely, but the booleans inside it shouldn't
    # get individual comments since they're part of a larger varying slice.
    assert obj.y


# Test for duplicate param names at different nesting levels
@fails_with_output("""
Failing test case: test_inquisitor_duplicate_param_names(
    # The test always failed when commented parts were varied together.
    kw=0,  # or any other generated value
    b={
        'kw': '',  # or any other generated value
        'c': True,
    },
)
""")
@settings(print_blob=False, derandomize=True)
@given(kw=st.integers(), b=st.fixed_dictionaries({"kw": st.text(), "c": st.booleans()}))
def test_inquisitor_duplicate_param_names(kw, b):
    # Both "kw" (top-level) and "b['kw']" can vary - they get separate comments
    # even though they have the same name at different nesting levels.
    # b['c'] is the critical value that determines the failure.
    assert not b["c"]


# Test for multi-level nesting: bare, nested, and double-nested
class Outer:
    def __init__(self, inner, value):
        self.inner = inner
        self.value = value


class Inner:
    def __init__(self, x):
        self.x = x


@fails_with_output("""
Failing test case: test_inquisitor_multi_level_nesting(
    # The test always failed when commented parts were varied together.
    bare=0,  # or any other generated value
    outer=Outer(
        inner=Inner(x=0),  # or any other generated value
        value=True,
    ),
)
""")
@settings(print_blob=False, derandomize=True)
@given(
    bare=st.integers(),
    outer=st.builds(
        Outer, inner=st.builds(Inner, x=st.integers()), value=st.booleans()
    ),
)
def test_inquisitor_multi_level_nesting(bare, outer):
    # Comments on: bare (top-level) and outer.inner (nested). The inner.x slice
    # is the same as inner's slice since Inner has only one argument, so the
    # comment appears only once on inner. outer.value doesn't get a comment
    # because it's the critical value that determines the failure.
    assert not outer.value


@fails_with_output("""
Failing test case: test_inquisitor_borrowed_value_does_not_vary_what_follows(
    # The test always failed when commented parts were varied together.
    a=False,  # or any other generated value
    b=True,
    c=[],  # or any other generated value
    d=True,
    e=False,  # or any other generated value
)
""")
@settings(print_blob=False, derandomize=True, max_examples=20)
@given(st.booleans(), st.booleans(), st.lists(st.none()), st.booleans(), st.booleans())
def test_inquisitor_borrowed_value_does_not_vary_what_follows(a, b, c, d, e):
    # We try each argument with the value of another where the choices match,
    # which for c is to continue the list. That uses up the choices for d and
    # e, and if we drew those afresh then the test could pass, as if because
    # of c. Few enough examples that we haven't already seen c vary.
    assert not (b and d)


@st.composite
def _some_integers(draw, n):
    return [draw(st.integers(0, 1000)) for _ in range(n)]


@fails_with_output("""
Failing test case: test_inquisitor_varies_the_argument_and_not_an_empty_one_before_it(
    a=[],
    b=[0, 0],
    c=(0, 0, 0),  # or any other generated value
)
""")
@settings(print_blob=False, derandomize=True)
@given(
    _some_integers(0),
    _some_integers(2),
    st.tuples(st.integers(), st.integers(), st.integers()),
)
def test_inquisitor_varies_the_argument_and_not_an_empty_one_before_it(a, b, c):
    # a and b have the same label and start at the same choice, because a makes
    # none. If we varied a in place of b, we'd see the same failure every time
    # and conclude that b could be anything.
    assert not (b[0] < 500 and b[1] < 500)


@dataclass
class Pair:
    first: object
    second: int


@st.composite
def _nested_pairs(draw, depth):
    if depth == 0:
        return draw(st.integers(0, 1000))
    return draw(st.builds(Pair, _nested_pairs(depth - 1), st.integers(0, 1000)))


@fails_with_output("""
Failing test case: test_inquisitor_varies_the_argument_and_not_what_it_is_part_of(
    pair=Pair(
        0,  # or any other generated value
        0,
    ),
)
""")
@settings(print_blob=False, derandomize=True)
@given(_nested_pairs(1))
def test_inquisitor_varies_the_argument_and_not_what_it_is_part_of(pair):
    # The pair and its first part have the same label and start at the same
    # choice. If we varied the whole pair in place of its first part, the test
    # would sometimes pass, and we'd wrongly say nothing about the first part.
    assert pair.second >= 500


def test_inquisitor_runs_the_test_once_for_each_value_of_an_argument():
    # We draw an argument afresh many times. When it has few possible values,
    # most of those are ones we've had, which we find out before the test runs.
    calls = 0

    @settings(print_blob=False, derandomize=True, database=None)
    @given(st.booleans(), st.booleans(), st.sampled_from("ab"), st.integers())
    def test(a, b, c, n):
        nonlocal calls
        calls += 1
        assert n < 1000

    with pytest.raises(AssertionError) as err:
        test()
    assert "\n".join(err.value.__notes__).count("or any other generated value") == 3
    assert calls < 100


def test_explain_does_not_crash_with_per_run_labels():
    # Regression test for https://github.com/HypothesisWorks/hypothesis/issues/4708.
    # If a strategy constructed inside a composite draws from st.just() of a
    # fresh instance of a user-defined class, the resulting OneOfStrategy has
    # a different label on each test invocation. The explain phase would
    # previously assert equal labels between the shrink target and a replayed
    # result, which is not guaranteed to hold.
    class W:
        def __init__(self, a):
            self.a = a

    inner = st.one_of(st.integers(), st.tuples(st.integers(), st.integers()))
    elements = st.tuples(inner, st.just(0))
    structured = st.lists(elements, min_size=1, max_size=3)

    @st.composite
    def wrapped(draw):
        return draw(st.one_of(st.just(W(None)), structured.map(W)))

    minimal(
        wrapped(),
        lambda x: isinstance(x.a, list),
        settings=settings(phases=(Phase.generate, Phase.shrink, Phase.explain)),
    )
