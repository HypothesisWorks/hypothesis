# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import bdb
import threading
import time
from random import Random

import pytest

from hypothesis import given, strategies as st
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import solver as solver_module
from hypothesis.extra.hypofuzz.corpus import Choices
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget
from hypothesis.extra.hypofuzz.solver import Solver, solver_available

pytestmark = pytest.mark.skipif(
    not solver_available(), reason="requires hypothesis-crosshair"
)

# large enough that we won't generate it by chance, and not in the source as a
# constant which Hypothesis would try.
MAGIC = 2**40 + 7 * 11


@pytest.fixture(autouse=True)
def solver_is_not_broken(monkeypatch):
    # so that a test which has to interrupt the solver doesn't stop the rest
    monkeypatch.setattr(Solver, "broken", False)


def fuzz_target(test):
    target = FuzzTarget.from_hypothesis_test(
        test, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()
    return target


@given(st.integers())
def hard_branch(n):
    if n * 3 + 1 == MAGIC * 3 + 1:
        pass


def test_explore_finds_hard_branch():
    target = fuzz_target(hard_branch)
    target.run_one()
    found = target.solver.explore(timeout=10)
    assert (MAGIC,) in found
    assert target.solver.explore_time > 0
    # and we can still collect coverage afterwards
    target.run_one()
    assert not target.failed_fatally


@given(st.lists(st.integers(0, 100)))
def many_paths(xs):
    for x in xs:
        if x % 7 == 3:
            pass


@given(st.integers())
def never_returns(n):
    while True:
        pass


def test_sessions_carry_on_from_the_last():
    target = fuzz_target(many_paths)
    target.run_one()
    solver = target.solver
    found = solver.explore(timeout=0.3, warm_start=[(False,)])
    assert found
    runner = solver.runner
    assert runner is not None
    assert not solver.exhausted
    assert solver.replayed == {Choices((False,))}

    more = solver.explore(timeout=0.3)
    assert solver.runner is runner
    assert solver.replayed == {Choices((False,))}
    # it explores new paths, rather than the same ones again
    assert not set(more) <= set(found)


def test_interrupts_a_test_case_which_overruns(monkeypatch):
    monkeypatch.setattr(solver_module, "HARD_LIMIT_GRACE", 0.2)
    target = fuzz_target(never_returns)
    solver = Solver(target._execute_once, Random(0))
    assert solver.explore(timeout=0.3) == []
    # hurrying the solver up doesn't stop a test which never asks it anything,
    # so we had to interrupt it: once the session was over, and we'd waited
    # as long again for it to stop by itself, and again after hurrying it.
    assert 0.3 + 0.2 + 0.2 < solver.explore_time < 5
    # We can't trust the solver after that, in this session or any other.
    assert solver.runner is None
    assert Solver.broken
    assert not solver_available()


def test_solver_still_works_after_an_interrupt(monkeypatch):
    monkeypatch.setattr(solver_module, "HARD_LIMIT_GRACE", 0.2)
    target = fuzz_target(never_returns)
    Solver(target._execute_once, Random(0)).explore(timeout=0.3)
    assert Solver.broken
    # We stop using it because it might not, but it had the time to unwind.
    monkeypatch.setattr(Solver, "broken", False)
    target = fuzz_target(many_paths)
    target.run_one()
    assert target.solver.explore(timeout=0.3)


@given(st.integers())
def hurried(n):
    solver_module._hurry_solver()
    if n > 5:
        pass


def test_hurried_solver_gives_up_on_the_test_case_and_carries_on():
    target = fuzz_target(hurried)
    target.run_one()
    solver = target.solver
    # the solver discards each test case as soon as it has to ask anything
    assert solver.explore(timeout=0.3) == []
    assert solver.time_per_input.observed
    # which it cleans up after, so we can still use it
    assert not Solver.broken
    target = fuzz_target(many_paths)
    target.run_one()
    assert target.solver.explore(timeout=0.3)


def test_probe_only_replays():
    target = fuzz_target(many_paths)
    target.run_one()
    solver = target.solver
    assert not solver.replay_cost.observed
    warm_start = [(False,), (True, 3, False)]
    found = solver.explore(timeout=10, warm_start=warm_start, probe=True)
    # replaying an input doesn't find anything
    assert found == []
    assert solver.explore_time == 0
    assert solver.replay_cost.observed
    assert solver.replayed == {Choices(choices) for choices in warm_start}
    assert not solver.exhausted
    # Then we know what it costs to replay the rest of a corpus, and until
    # we've explored anything that's our best guess at how long that takes.
    assert solver.switch_cost(100) > solver.switch_cost(1) > 0
    assert not solver.time_per_input.observed
    assert solver.seconds_per_input == solver.replay_cost.seconds


def test_estimates_the_time_for_each_input():
    target = fuzz_target(many_paths)
    target.run_one()
    solver = target.solver
    solver.expect_inputs_to_take(123.0)
    assert solver.seconds_per_input == 123.0
    solver.explore(timeout=0.3)
    assert 0 < solver.seconds_per_input < 1
    # we've yet to replay anything, so that's still a guess
    solver.expect_inputs_to_take(500.0)
    assert solver.replay_cost.seconds == 500.0
    assert solver.seconds_per_input < 1


def test_warm_start_is_setup_and_not_exploration():
    target = fuzz_target(hard_branch)
    target.run_one()
    solver = target.solver
    warm_start = [(1,), (2,), (3,)]
    solver.explore(timeout=10, warm_start=warm_start)
    assert solver.replayed == {Choices(choices) for choices in warm_start}
    assert solver.replay_cost.observed
    assert solver.replay_cost.seconds > 0
    assert solver.switch_cost(10) == pytest.approx(
        10 * solver.replay_cost.seconds + solver.shutdown.seconds
    )


def test_warm_start_is_not_left_queued_for_the_next_session():
    target = fuzz_target(many_paths)
    target.run_one()
    solver = target.solver
    warm_start = [(True, n, False) for n in range(50)]
    solver.explore(timeout=0.3, warm_start=warm_start)
    # we ran out of time part of the way through
    assert 0 < len(solver.replayed) < len(warm_start)
    assert not solver.runner.provider._replay_queue
    assert solver.explore_time == 0


def test_flaky_failure_does_not_end_fuzzing():
    seen = []

    @given(st.integers())
    def flaky(n):
        if n * 3 + 1 == MAGIC * 3 + 1:
            seen.append(n)
            assert len(seen) > 2

    target = fuzz_target(flaky)
    target.run_one()
    target.solver.explore(timeout=10)
    assert seen
    assert not target.failed_fatally


def test_solver_needs_its_backend(monkeypatch):
    monkeypatch.delitem(solver_module.AVAILABLE_PROVIDERS, solver_module.BACKEND)
    assert not solver_available()


def test_solver_needs_the_main_thread():
    result = []
    thread = threading.Thread(target=lambda: result.append(solver_available()))
    thread.start()
    thread.join()
    assert result == [False]


def test_sessions_only_run_the_test_with_the_solver():
    target = fuzz_target(many_paths)
    target.run_one()
    providers = []

    def execute(data):
        providers.append(type(data.provider).__name__)
        target._execute_once(data)

    solver = Solver(execute, Random(0))
    for _ in range(3):
        solver.explore(timeout=0.2)
    assert set(providers) == {"CrossHairPrimitiveProvider"}


def test_session_with_no_time_does_nothing():
    target = fuzz_target(many_paths)
    target.run_one()
    solver = target.solver
    assert solver.explore(timeout=-1) == []
    assert not solver.time_per_input.observed
    assert solver.explore_time == 0


def test_interrupted_after_finishing_some_inputs(monkeypatch):
    monkeypatch.setattr(solver_module, "HARD_LIMIT_GRACE", 0.2)

    @given(st.lists(st.booleans()))
    def hangs_on_longer_lists(xs):
        while len(xs) >= 2:
            pass

    target = fuzz_target(hangs_on_longer_lists)
    solver = Solver(target._execute_once, Random(0))
    assert solver.explore(timeout=0.3)
    assert Solver.broken
    assert 0 < solver.time_per_input.seconds < 0.3
    # what we lost to the one which hung counts against the solver
    assert solver.explore_time > 0.3


def test_session_stops_when_asked():
    target = fuzz_target(many_paths)
    target.run_one()
    solver = target.solver
    asked = []

    def should_stop():
        asked.append(len(asked))
        return len(asked) > 3

    found = solver.explore(timeout=60, should_stop=should_stop)
    assert 0 < len(found) <= 3
    assert len(asked) == 4
    assert solver.explore_time < 30
    # ...in a state which the next session can carry on from
    assert solver.runner is not None
    assert not solver.exhausted


def test_error_in_solver_ends_the_session():
    def broken(data):
        data.draw(st.integers())
        raise RuntimeError("not the test's fault")

    solver = Solver(broken, Random(0))
    assert solver.explore(timeout=10) == []
    assert solver.runner is None
    assert not solver.exhausted
    # which is time spent on the solver for nothing
    assert solver.explore_time > 0


@pytest.mark.parametrize("exception", [KeyboardInterrupt, bdb.BdbQuit])
def test_the_user_stopping_is_not_an_error_in_the_solver(exception):
    def interrupted(data):
        raise exception

    with pytest.raises(exception):
        Solver(interrupted, Random(0)).explore(timeout=10)


def test_solver_discarding_too_much_is_not_exhausted():
    target = fuzz_target(many_paths)
    target.run_one()
    solver = target.solver
    solver.explore(timeout=0.2, warm_start=[(False,)])
    assert solver.replayed
    # as the engine does when it gives up on a backend which keeps discarding
    solver.runner._switch_to_hypothesis_provider = True
    assert solver.explore(timeout=0.2) == []
    assert not solver.exhausted
    # we start afresh, and it works again
    assert solver.runner is None
    assert not solver.replayed
    assert solver.explore(timeout=0.2)


def test_time_limit_hurries_then_interrupts_then_waits():
    start = time.perf_counter()
    raised = []
    with (
        pytest.raises(solver_module._SessionOver),
        solver_module._time_limit(0.05, patience=0.05) as fired,
    ):
        while True:
            try:
                while True:
                    pass
            except solver_module._SessionOver:
                raised.append(time.perf_counter() - start)
                if len(raised) == 2:
                    raise
    assert fired[:2] == ["hurried", "interrupted"]
    assert fired[2:] == ["waited"] * 9 + ["interrupted"]
    assert raised[0] == pytest.approx(0.1, abs=0.04)
    # we give whatever caught that ten times as long before trying again
    assert raised[1] == pytest.approx(0.6, abs=0.1)
