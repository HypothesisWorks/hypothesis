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
import math
import threading
import time
from random import Random

import pytest

from hypothesis import given, strategies as st
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import hypofuzz, solver as solver_module
from hypothesis.extra.hypofuzz.bayes import BehaviorRate
from hypothesis.extra.hypofuzz.corpus import Choices
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget
from hypothesis.extra.hypofuzz.provider import QueuePriority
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


# How a target chooses between fuzzing and the solver


def eager_to_solve(target, *, age=10_000.0):
    # a posterior so optimistic that we choose the solver whenever we consider
    # it, for a target which we've been fuzzing for a while.
    target.solver_rate = BehaviorRate(prior_behaviors=1e9)
    target.rate.update(behaviors=0, seconds=age)


def consider_solver(target):
    # we only consider the solver once we've run everything that's queued
    target._choose_source_at = math.inf
    while target.provider._choices_queue:
        target.run_one()
    target._choose_source_at = 0
    target._maybe_use_solver()


def fuzz(target, n=50):
    # ...and then run whatever that leaves queued
    while (n := n - 1) >= 0 or target.provider._choices_queue:
        if target.has_found_failure:
            break
        target.run_one()


def sessions(target, monkeypatch, *, fake=False):
    """The arguments to each solver session which this target goes on to run."""
    explore = target.solver.explore
    calls = []

    def recording(**kwargs):
        calls.append(kwargs)
        return [] if fake else explore(**kwargs)

    monkeypatch.setattr(target.solver, "explore", recording)
    return calls


def probed(target, *, seconds_per_input):
    """As if we had measured how long this target's solver takes."""
    target.solver.replay_cost.update(seconds_per_input)
    target.solver.time_per_input.update(seconds_per_input)
    target.solver.shutdown.update(seconds_per_input)


def unreplayed(target):
    return len(target.provider.corpus.fingerprints)


@given(st.integers())
def fails_on_hard_branch(n):
    assert n * 3 + 1 != MAGIC * 3 + 1


def test_target_probes_and_then_explores(monkeypatch):
    target = fuzz_target(fails_on_hard_branch)
    fuzz(target)
    eager_to_solve(target)
    calls = sessions(target, monkeypatch)

    consider_solver(target)
    assert [call["probe"] for call in calls] == [True]
    assert 0 < len(target.solver.replayed) <= hypofuzz.SOLVER_PROBE_SIZE
    assert not target.has_found_failure

    consider_solver(target)
    assert [call["probe"] for call in calls] == [True, False]
    # a session may be too short to get as far as the failure
    for _ in range(50):
        fuzz(target)
        if target.has_found_failure:
            break
        consider_solver(target)
    assert target.has_found_failure


def test_solver_is_credited_with_what_it_finds():
    target = fuzz_target(hard_branch)
    fuzz(target)
    eager_to_solve(target)
    for _ in range(50):
        consider_solver(target)
        fuzz(target)
        if target.provider.behaviors_by_origin[QueuePriority.SOLVER]:
            break
    assert target.provider.behaviors_by_origin[QueuePriority.SOLVER] > 0
    target.sample_rate(Random(0))
    assert target.solver_rate.total_seconds == target.solver.explore_time > 0
    assert target.age == target.rate.total_seconds + target.solver.explore_time


def test_probes_once_target_is_old_enough_whatever_the_rates(monkeypatch):
    target = fuzz_target(hard_branch)
    fuzz(target)
    calls = sessions(target, monkeypatch, fake=True)
    target.solver_rate = BehaviorRate(prior_behaviors=1e-9, prior_seconds=1e9)
    # we guess that the solver takes a second for each input, and so won't
    # try it until we've spent as long as that on this target.
    monkeypatch.setattr(hypofuzz, "SOLVER_SLOWDOWN", 0)
    target.solver.replay_cost.seconds = 1.0
    monkeypatch.setattr(target.solver, "expect_inputs_to_take", lambda seconds: None)
    consider_solver(target)
    assert calls == []

    target.rate.update(behaviors=0, seconds=10.0)
    consider_solver(target)
    (call,) = calls
    assert call["probe"]
    assert len(call["warm_start"]) == min(
        unreplayed(target), hypofuzz.SOLVER_PROBE_SIZE
    )
    # for no longer than we've spent on the target so far
    assert call["timeout"] == pytest.approx(target.age)


def test_probe_does_not_make_a_target_more_attractive():
    target = fuzz_target(hard_branch)
    fuzz(target)
    eager_to_solve(target)
    session = target._plan_session()
    assert session.probe
    # it only costs us, so the worker sees what fuzzing would find
    assert target.sample_rate(Random(0)) < 1e6


def test_worker_sees_the_solver_rate_net_of_what_a_session_costs():
    target = fuzz_target(hard_branch)
    fuzz(target)
    probed(target, seconds_per_input=1.0)
    eager_to_solve(target, age=400.0)
    session = target._plan_session()
    assert not session.probe
    assert session.cost == target.solver.switch_cost(unreplayed(target))
    assert session.timeout == pytest.approx(math.sqrt(session.cost * target.age))
    exploring = 1 - session.cost / session.timeout
    assert 0.5 < exploring < 1
    draws = [target.sample_rate(Random(i)) for i in range(20)]
    expected = [
        BehaviorRate(prior_behaviors=1e9).sample(Random(i)) * exploring
        for i in range(20)
    ]
    assert sum(draws) == pytest.approx(sum(expected), rel=0.01)


def test_worker_does_not_count_on_a_session_we_would_not_run():
    target = fuzz_target(hard_branch)
    fuzz(target)
    probed(target, seconds_per_input=10.0)
    # too young to commit for as long as a session would take
    eager_to_solve(target, age=5.0)
    assert target._plan_session() is None
    assert target.sample_rate(Random(0)) < 1e6


def test_target_does_not_use_solver_when_fuzzing_is_better(monkeypatch):
    target = fuzz_target(hard_branch)
    fuzz(target)
    probed(target, seconds_per_input=0.01)
    calls = sessions(target, monkeypatch, fake=True)
    eager_to_solve(target)
    target.solver_rate = BehaviorRate(prior_behaviors=1e-9, prior_seconds=1e9)
    consider_solver(target)
    assert calls == []


def test_target_waits_until_a_session_would_be_worthwhile(monkeypatch):
    target = fuzz_target(hard_branch)
    fuzz(target)
    probed(target, seconds_per_input=10.0)
    calls = sessions(target, monkeypatch, fake=True)
    eager_to_solve(target, age=5.0)
    consider_solver(target)
    assert calls == []
    # we'll look again soon, in case it is by then
    waiting = target._choose_source_at - target.provider.elapsed_time
    assert waiting == pytest.approx(hypofuzz.MIN_COMMITMENT)

    eager_to_solve(target)
    consider_solver(target)
    assert len(calls) == 1


def test_session_is_long_enough_for_a_slow_test(monkeypatch):
    target = fuzz_target(hard_branch)
    fuzz(target)
    probed(target, seconds_per_input=70.0)
    calls = sessions(target, monkeypatch, fake=True)
    cost = target.solver.switch_cost(unreplayed(target))
    assert cost >= 140

    # after a minute of fuzzing, it's too soon to commit for long enough to
    # explore even one input.
    eager_to_solve(target, age=60.0)
    consider_solver(target)
    assert calls == []
    # After a few days we would, and for much longer than one input takes.
    eager_to_solve(target, age=300_000.0)
    consider_solver(target)
    (call,) = calls
    assert call["timeout"] >= cost + 70


def test_cheap_switches_still_leave_time_for_an_input(monkeypatch):
    target = fuzz_target(hard_branch)
    fuzz(target)
    probed(target, seconds_per_input=1.0)
    # switching costs so little that we'd otherwise commit for less than the
    # time one input takes
    target.solver.replay_cost.seconds = target.solver.shutdown.seconds = 1e-6
    calls = sessions(target, monkeypatch, fake=True)
    eager_to_solve(target)
    consider_solver(target)
    (call,) = calls
    assert call["timeout"] == pytest.approx(1.0, abs=0.01)


def test_commits_to_fuzzing_for_as_long_as_it_would_to_the_solver(monkeypatch):
    target = fuzz_target(hard_branch)
    fuzz(target)
    probed(target, seconds_per_input=1.0)
    calls = sessions(target, monkeypatch, fake=True)
    eager_to_solve(target, age=400.0)
    target.solver_rate = BehaviorRate(prior_behaviors=1e-9, prior_seconds=1e9)
    session = target._plan_session()
    consider_solver(target)
    assert calls == []
    waiting = target._choose_source_at - target.provider.elapsed_time
    assert waiting == pytest.approx(session.timeout, rel=0.01)
    target._maybe_use_solver()
    assert calls == []


def test_reconsiders_straight_after_a_session(monkeypatch):
    target = fuzz_target(hard_branch)
    fuzz(target)
    probed(target, seconds_per_input=1.0)
    calls = sessions(target, monkeypatch, fake=True)
    eager_to_solve(target)
    consider_solver(target)
    assert len(calls) == 1
    target._maybe_use_solver()
    assert len(calls) == 2


def test_does_not_judge_the_solver_before_running_what_it_found(monkeypatch):
    target = fuzz_target(hard_branch)
    fuzz(target)
    probed(target, seconds_per_input=1.0)
    calls = sessions(target, monkeypatch, fake=True)
    eager_to_solve(target)
    consider_solver(target)
    assert len(calls) == 1

    # We have what the session found still to run, and its time already.
    target.provider._enqueue(QueuePriority.SOLVER, (1,))
    target.solver.explore_time += 100
    target._maybe_use_solver()
    assert len(calls) == 1
    assert target._plan_session() is None
    target._update_rates()
    assert target.solver_rate.total_seconds == 0
    # Once we've run it, we count the two together.
    while target.provider._choices_queue:
        target.run_one()
    target._update_rates()
    assert target.solver_rate.total_seconds == 100


def test_target_without_solver_only_fuzzes():
    target = fuzz_target(hard_branch)
    target.solver = None
    target._choose_source_at = 0
    for _ in range(20):
        target.run_one()
    assert target._plan_session() is None
    assert target.sample_rate(Random(0)) > 0
    assert target.solver_rate.total_seconds == 0


def test_exhausted_solver_is_not_used_again():
    @given(st.booleans())
    def two_paths(b):
        if b:
            pass

    target = fuzz_target(two_paths)
    fuzz(target)
    providers = []

    def execute(data):
        providers.append(type(data.provider).__name__)
        target._execute_once(data)

    target.solver = Solver(execute, Random(0))
    target.solver.explore(timeout=10)
    assert target.solver.exhausted
    assert set(providers) == {"CrossHairPrimitiveProvider"}
    eager_to_solve(target)
    assert target._plan_session() is None


def test_solver_which_never_finishes_is_not_used_again(monkeypatch):
    monkeypatch.setattr(solver_module, "HARD_LIMIT_GRACE", 0.2)
    target = fuzz_target(never_returns)
    target.solver = Solver(target._execute_once, Random(0))
    target.solver.explore(timeout=0.2)
    assert Solver.broken
    # the time we lost counts against it
    target._update_rates()
    assert target.solver_rate.total_seconds > 0.6
