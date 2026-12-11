# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from functools import partial
from random import Random

import pytest

from hypothesis import given, strategies as st
from hypothesis.control import BuildContext
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import hypofuzz
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget
from hypothesis.extra.hypofuzz.provider import QueuePriority
from hypothesis.extra.hypofuzz.seeds import seeds
from hypothesis.extra.hypofuzz.solver import Solver, solver_available
from hypothesis.internal.conjecture.data import ConjectureData

pytestmark = pytest.mark.skipif(
    not solver_available(), reason="requires hypothesis-crosshair"
)

# large enough that we won't generate it by chance, and not in the source as a
# constant which Hypothesis would try.
MAGIC = 2**40 + 7 * 11


def fuzz_target(test):
    target = FuzzTarget.from_hypothesis_test(
        test, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()
    return target


def test_explore_finds_hard_branch():
    @given(st.integers())
    def test(n):
        if n * 3 + 1 == MAGIC * 3 + 1:
            pass

    target = fuzz_target(test)
    target.run_one()
    found = target.solver.explore(
        partial(target._execute_once, observability_callback=None)
    )
    assert (MAGIC,) in found
    # and we can still collect coverage afterwards
    target.run_one()
    assert not target.failed_fatally


def test_explore_stops_at_time_limit():
    @given(st.integers())
    def test(n):
        while True:
            pass

    target = fuzz_target(test)
    solver = Solver(Random(0))
    found = solver.explore(
        partial(target._execute_once, observability_callback=None), timeout=0.5
    )
    assert found == []
    assert solver.elapsed_time < 5
    # we interrupted the solver, and so start afresh next time
    assert solver.provider is None


def test_search_finds_choices_for_uninvertible_example():
    @st.composite
    def pairs(draw):
        return (draw(st.integers()) * 2, draw(st.sampled_from("abc")))

    strategy = pairs()
    choices = Solver(Random(0)).search({"x": strategy}, {"x": (10, "b")})
    assert choices is not None
    data = ConjectureData.for_choices(choices)
    with BuildContext(data, wrapped_test=lambda: None):
        assert data.draw(strategy) == (10, "b")


def test_search_returns_none_for_impossible_example():
    assert Solver(Random(0)).search({"x": st.integers(0, 10)}, {"x": 11}) is None


def test_stuck_target_asks_solver(monkeypatch):
    monkeypatch.setattr(hypofuzz, "SOLVER_STUCK_THRESHOLD", 10)
    monkeypatch.setattr(hypofuzz, "SOLVER_TIME_LIMIT", 1.0)

    @given(st.integers())
    def test(n):
        assert n * 3 + 1 != MAGIC * 3 + 1

    target = fuzz_target(test)
    target._solve_after = 10
    for _ in range(1000):
        if target.has_found_failure:
            break
        target.run_one()
    assert target.has_found_failure
    assert target.solver.sessions == 1


def test_seeds_are_searched_for_by_solver():
    @st.composite
    def doubled(draw):
        return draw(st.integers()) * 2

    @seeds([{"n": MAGIC * 2}])
    @given(doubled())
    def test(n):
        assert n != MAGIC * 2

    target = fuzz_target(test)
    for _ in range(20):
        if target.has_found_failure:
            break
        target.run_one()
    assert target.has_found_failure
    assert target.seed_counts == {"searched": 1}
    assert QueuePriority.SEED not in target.provider.behaviors_by_origin
