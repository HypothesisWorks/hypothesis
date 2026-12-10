# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import multiprocessing
import os
import sys
import threading
import time

import pytest

import hypothesis
from hypothesis import given, settings, strategies as st
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import coverage
from hypothesis.extra.hypofuzz.database import (
    DatabaseEvent,
    DatabaseEventKey,
    FailureState,
    HypofuzzDatabase,
)
from hypothesis.extra.hypofuzz.hypofuzz import (
    FailedFatally,
    FuzzTarget,
    FuzzWorker,
    FuzzWorkerHub,
)
from hypothesis.extra.hypofuzz.provider import QueuePriority, _should_save_timed_report
from hypothesis.stateful import RuleBasedStateMachine, get_state_machine_test, rule

from tests.hypofuzz.common import collect, setup_test_code


def fuzz_target(test):
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test, database=db)
    target._enter_fixtures()
    return target


def run(target, choices=None):
    """Run one input from the mutator or the queue, and return what was drawn."""
    target.provider._choices_queue.clear()
    if choices is not None:
        target.provider._enqueue(QueuePriority.COVERING, choices)
    target.run_one()
    nodes = target.provider.most_recent_observation.metadata.choice_nodes
    return tuple(node.value for node in nodes)


@given(st.lists(st.integers(), min_size=3))
def nonempty_lists(xs):
    pass


class Machine(RuleBasedStateMachine):
    @rule(n=st.integers())
    def step(self, n):
        pass


@pytest.mark.parametrize(
    "test", [nonempty_lists, get_state_machine_test(Machine, settings=settings())]
)
def test_replays_sequences_with_forced_choices(test):
    target = fuzz_target(test)
    for _ in range(20):
        choices = run(target)
        assert run(target, choices) == choices


def test_traces_packages_installed_outside_a_virtualenv():
    assert coverage.should_trace(str(coverage.stdlib_path / "site-packages" / "a.py"))
    assert not coverage.should_trace(os.__file__)


def run_hub(tmp_path, body, *, seconds):
    test_dir, _ = setup_test_code(tmp_path, f"@given(st.none())\ndef test(_): {body}")
    deadline = time.monotonic() + seconds

    class Hub(FuzzWorkerHub):
        _rebalance_interval = 0.1

        def _rebalance(self):
            if time.monotonic() > deadline:
                raise TimeoutError
            super()._rebalance()

    args = [str(test_dir), f"--rootdir={test_dir}"]
    try:
        Hub(nodeids=["test_a.py::test"], pytest_args=args, n_processes=1).start()
    finally:
        for process in multiprocessing.active_children():
            process.kill()


def test_hub_waits_for_slow_tests(tmp_path):
    with pytest.raises(TimeoutError):
        run_hub(tmp_path, "import time; time.sleep(1)", seconds=2)


def test_hub_reports_crashed_workers(tmp_path):
    with pytest.raises(SystemExit, match="a worker crashed"):
        run_hub(tmp_path, "import os; os._exit(1)", seconds=30)


def test_broken_fixture_does_not_break_other_tests():
    code = """
    @pytest.fixture
    def broken_teardown():
        yield
        raise ValueError

    @pytest.fixture
    def broken(broken_teardown):
        raise ValueError

    @given(st.none())
    def test_a(broken, _): ...

    @given(st.none())
    def test_b(_): ...
    """
    a, b = collect(code).fuzz_targets
    worker = FuzzWorker(pytest_args=[], shared_state={})
    with pytest.raises(FailedFatally):
        worker._switch_to_target(a)
    worker._switch_to_target(b)


def test_saves_flaky_failures():
    calls = []

    @given(st.integers())
    def test(n):
        calls.append(n)
        assert len(calls) > 1, "only the first time"

    target = fuzz_target(test)
    target.run_one()

    failures = target.database.failure_observations(state=FailureState.UNSHRUNK)
    failure = failures.fetch(target.database_key, (calls[0],))
    assert "only the first time" in failure.metadata.traceback


def test_receives_inputs_from_the_listener_thread():
    target = fuzz_target(nonempty_lists)
    target.run_one()
    provider = target.provider
    sent, received = {(n,) for n in range(50_000)}, set()

    def listener():
        for choices in sent:
            provider.on_event(
                DatabaseEvent("save", b"", DatabaseEventKey.CORPUS, choices)
            )

    thread = threading.Thread(target=listener)
    interval = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        thread.start()
        while thread.is_alive():
            received.add(provider._test_case_choices()[0])
    finally:
        thread.join()
        sys.setswitchinterval(interval)
    while (queued := provider._test_case_choices())[1] is not None:
        received.add(queued[0])
    assert not sent - received


def test_buckets_labelled_targets():
    @given(st.integers(1024, 2047))
    def test(n):
        hypothesis.target(n, label="size")

    target = fuzz_target(test)
    for _ in range(50):
        target.run_one()
    assert sum(isinstance(b, str) for b in target.provider.corpus.behavior_counts) == 1


def test_retries_in_recursive_strategies_are_not_behaviors():
    # Hypothesis's event for a retry includes the strategy's repr, and hence n.
    def trees(n):
        return st.recursive(st.just(n), st.lists, max_leaves=1)

    @given(st.integers().flatmap(trees))
    def test(tree):
        pass

    target = fuzz_target(test)
    for _ in range(100):
        target.run_one()
    assert not any(isinstance(b, str) for b in target.provider.corpus.behavior_counts)


def test_timed_reports_slow_down_over_five_minutes():
    assert _should_save_timed_report(20, last_saved_at=12)
    assert not _should_save_timed_report(359, last_saved_at=300)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="needs sys.monitoring")
def test_branch_cache_does_not_outlive_code():
    # Successive code objects here are likely to have the same id.
    for i in range(20):
        code = compile("if x: x = 2", f"/generated_{i}.py", "exec")
        with coverage.CoverageCollector() as collector:
            exec(code, {"x": 1})
        assert code.co_filename in {b.start.filename for b in collector.branches}
        key = id(code)
        del code
        assert key not in coverage._BRANCHES_BY_OFFSET
