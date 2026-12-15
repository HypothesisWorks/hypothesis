# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import inspect
import multiprocessing
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import hypothesis
from hypothesis import given, settings, strategies as st
from hypothesis.database import (
    DirectoryBasedExampleDatabase,
    InMemoryExampleDatabase,
)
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
    SkippedDuringSetup,
)
from hypothesis.extra.hypofuzz.provider import QueuePriority, _should_save_timed_report
from hypothesis.stateful import RuleBasedStateMachine, get_state_machine_test, rule

from tests.hypofuzz.common import (
    collect,
    fuzz,
    setup_test_code,
    wait_for,
    wait_for_test_key,
)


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
    if sys.monitoring.get_tool(sys.monitoring.COVERAGE_ID) is not None:
        pytest.skip("coverage keeps every code object alive")
    # Successive code objects here are likely to have the same id.
    for i in range(20):
        code = compile("if x: x = 2", f"/generated_{i}.py", "exec")
        with coverage.CoverageCollector() as collector:
            exec(code, {"x": 1})
        assert code.co_filename in {b.start.filename for b in collector.branches}
        key = id(code)
        del code
        assert key not in coverage._BRANCHES_BY_OFFSET


def switch_to_first_of(code):
    """Collect test_a and test_b, and set up the fixtures for test_a."""
    a, b = collect(code).fuzz_targets
    assert (a.test_fn.__name__, b.test_fn.__name__) == ("test_a", "test_b")
    worker = FuzzWorker(pytest_args=[], shared_state={})
    return worker, a, b


SETUP_PROBLEMS = {
    "fixture": """
    @pytest.fixture
    def broken():
        {problem}

    @given(st.none())
    def test_a(broken, _): ...

    @given(st.none())
    def test_b(_): ...
    """,
    "setUp": """
    import unittest

    class TestA(unittest.TestCase):
        def setUp(self):
            {problem}

        @given(st.none())
        def test_a(self, _): ...

    @given(st.none())
    def test_b(_): ...
    """,
    "setUpClass": """
    import unittest

    class TestA(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            {problem}

        @given(st.none())
        def test_a(self, _): ...

    @given(st.none())
    def test_b(_): ...
    """,
}


@pytest.mark.parametrize("where", SETUP_PROBLEMS)
@pytest.mark.parametrize(
    "problem", ["pytest.fail('went wrong')", "raise ValueError('went wrong')"]
)
def test_failure_during_setup_is_fatal_for_that_test_only(where, problem):
    worker, a, b = switch_to_first_of(SETUP_PROBLEMS[where].format(problem=problem))
    with pytest.raises(FailedFatally):
        worker._switch_to_target(a)
    assert a.failed_fatally
    assert "went wrong" in a.database.fatal_failures.fetch(a.database_key).traceback

    worker._switch_to_target(b)
    b.run_one()


@pytest.mark.parametrize("where", SETUP_PROBLEMS)
@pytest.mark.parametrize(
    "problem", ["pytest.skip('not today')", "raise unittest.SkipTest('not today')"]
)
def test_skip_during_setup_skips_that_test_only(where, problem):
    code = "import unittest\n" + inspect.cleandoc(SETUP_PROBLEMS[where])
    worker, a, b = switch_to_first_of(code.format(problem=problem))
    with pytest.raises(SkippedDuringSetup):
        worker._switch_to_target(a)
    assert a.skipped_dynamically
    assert not a.failed_fatally
    # saved like a skip from inside the test, which the dashboard knows to
    # show as skipped rather than as a failure.
    failures = a.database.failure_observations(state=FailureState.SHRUNK)
    skip = failures.fetch(a.database_key, ())
    assert "Skip" in skip.status_reason
    assert "not today" in skip.metadata.traceback

    worker._switch_to_target(b)
    b.run_one()


def test_failure_during_teardown_is_fatal_for_that_test_only():
    code = """
    @pytest.fixture
    def broken():
        yield
        pytest.fail("went wrong")

    @given(st.none())
    def test_a(broken, _): ...

    @given(st.none())
    def test_b(_): ...
    """
    worker, a, b = switch_to_first_of(code)
    worker._switch_to_target(a)
    a.run_one()
    worker._switch_to_target(b)
    assert a.failed_fatally
    assert "went wrong" in a.database.fatal_failures.fetch(a.database_key).traceback
    b.run_one()


@pytest.mark.parametrize("problem", ["pytest.fail('went wrong')", "pytest.skip()"])
def test_worker_survives_a_problem_during_setup(tmp_path, problem):
    code = f"""
    @pytest.fixture
    def broken():
        {problem}

    @given(st.none())
    def test_a(broken, _): ...

    @given(st.integers())
    def test_b(n): ...
    """
    test_dir, db_dir = setup_test_code(tmp_path, code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    with fuzz(test_dir):
        # test_a never runs, so it never registers a key.
        key = wait_for_test_key(db)

        def inputs():
            reports = db.reports.fetch(key)
            return max((sum(r.status_counts.values()) for r in reports), default=0)

        # The worker chooses between the tests at random, a hundred inputs at a
        # time, so by now it has almost certainly tried test_a...
        wait_for(lambda: inputs() >= 1000, timeout=60, interval=0.1)
        # ...and is still going.
        so_far = inputs()
        wait_for(lambda: inputs() > so_far, timeout=30, interval=0.1)


def test_shrunk_failure_replaces_the_unshrunk_one():
    @given(st.integers())
    def test(n):
        assert n < 1000

    target = fuzz_target(test)
    while not target.has_found_failure:
        target.run_one()

    db, key = target.database, target.database_key
    assert list(db.failures(state=FailureState.SHRUNK).fetch(key)) == [(1000,)]
    assert list(db.failures(state=FailureState.UNSHRUNK).fetch(key)) == []


def test_hub_shares_a_crashed_workers_tests_between_the_others(capsys):
    nodeids = [f"test_a.py::test_{i}" for i in range(40)]
    hub = FuzzWorkerHub(nodeids=nodeids, pytest_args=[], n_processes=4)
    hub.shared_states = [{"hub_state": {}} for _ in range(4)]
    hub.processes = [SimpleNamespace(pid=i, exitcode=None) for i in range(4)]

    def assigned():
        return [state["hub_state"].get("nodeids") for state in hub.shared_states]

    hub._rebalance()
    assert set().union(*assigned()) == set(nodeids)
    assert capsys.readouterr().err == ""

    hub.processes[1].exitcode = -11
    del hub.shared_states[1]["hub_state"]["nodeids"]
    for _ in range(2):
        hub._rebalance()
    live = [nodeids for nodeids in assigned() if nodeids is not None]
    assert len(live) == 3
    assert set().union(*live) == set(nodeids)
    # we say so, once
    assert capsys.readouterr().err.count("pid 1) exited unexpectedly") == 1


def test_explains_that_it_needs_a_database(tmp_path):
    # with no profile of its own, a test suite gets the "ci" profile in CI,
    # which has no database.
    (tmp_path / "test_a.py").write_text(
        "from hypothesis import given, strategies as st\n\n"
        "@given(st.none())\ndef test_a(_): ...\n",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["hypothesis", "fuzz", "--no-dashboard", "-n", "1", "--", str(tmp_path)],
        env={**os.environ, "CI": "true"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert result.returncode != 0
    assert "`settings().database` is None" in result.stderr
    assert "INTERNALERROR" not in result.stdout + result.stderr
