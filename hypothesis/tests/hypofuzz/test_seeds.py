# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from dataclasses import dataclass
from random import Random

import pytest

from hypothesis import example, given, strategies as st
from hypothesis.control import BuildContext
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget
from hypothesis.extra.hypofuzz.seeds import invert_example, seed_examples, seeds
from hypothesis.internal.conjecture.data import ConjectureData

MAGIC = "a string we won't generate by chance"


@dataclass
class Point:
    x: int
    y: float


def invert(strategies, example):
    return invert_example(
        strategies, example, wrapped_test=lambda: None, random=Random(0)
    )


@pytest.mark.parametrize(
    "strategy, value",
    [
        (st.integers(), 12345),
        (st.text(), MAGIC),
        (st.lists(st.integers() | st.none()), [1, None, 3]),
        (st.dictionaries(st.text(), st.booleans()), {"a": True, "b": False}),
        (st.builds(Point, st.integers(), st.floats(0, 10)), Point(1, 2.5)),
    ],
)
def test_inverted_choices_replay_to_the_example(strategy, value):
    choices = invert({"x": strategy}, {"x": value})
    data = ConjectureData.for_choices(choices)
    with BuildContext(data, wrapped_test=lambda: None):
        assert data.draw(strategy) == value


def test_inversion_approximates_what_it_cannot_invert():
    strategies = {"x": st.integers().map(lambda n: n * 2), "y": st.text()}
    choices = invert(strategies, {"x": 10, "y": MAGIC})
    # we still keep the part which we could invert
    assert MAGIC in choices


def test_inversion_skips_examples_for_other_arguments():
    assert invert({"x": st.integers()}, {"y": 1}) is None


def test_seed_examples_include_explicit_examples_and_seeds():
    @seeds(lambda: [{"x": 3, "y": "c"}])
    @example(1, "a")
    @example(x=2, y="b")
    @given(st.integers(), st.text())
    @seeds([{"x": 4, "y": "d"}])
    def test(x, y):
        pass

    assert sorted(seed_examples(test), key=lambda kw: kw["x"]) == [
        {"x": 1, "y": "a"},
        {"x": 2, "y": "b"},
        {"x": 3, "y": "c"},
        {"x": 4, "y": "d"},
    ]


def fuzz_target(test):
    target = FuzzTarget.from_hypothesis_test(
        test, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()
    return target


def test_seeds_discover_behaviors_for_the_corpus():
    reached = []

    @seeds([None, {"unrelated": 1}, "not a dict", {"s": MAGIC}])
    @given(st.text())
    def test(s):
        if s == MAGIC:
            reached.append(s)

    target = fuzz_target(test)
    for _ in range(20):
        target.run_one()

    assert reached


def test_explicit_examples_are_seeds():
    @example(MAGIC)
    @given(st.text())
    def test(s):
        assert s != MAGIC

    target = fuzz_target(test)
    for _ in range(20):
        if target.has_found_failure:
            break
        target.run_one()
    assert target.has_found_failure


def test_inversion_skips_examples_when_the_strategy_raises():
    strategy = st.integers().map(lambda n: 1 // 0)
    assert invert({"x": strategy}, {"x": 1}) is None


def test_inversion_skips_examples_when_the_strategy_rejects_everything():
    strategy = st.integers().filter(lambda n: False)
    assert invert({"x": strategy}, {"x": 1}) is None


def test_explicit_examples_with_too_many_arguments_are_skipped():
    @example(1, 2)
    @given(st.integers())
    def test(x):
        pass

    assert list(seed_examples(test)) == []


def test_seeds_which_fail_to_load_are_ignored():
    def load():
        raise ValueError("no such corpus")

    @seeds(load)
    @given(st.integers())
    def test(x):
        pass

    target = fuzz_target(test)
    for _ in range(5):
        target.run_one()
    assert target.provider.ninputs == 5
