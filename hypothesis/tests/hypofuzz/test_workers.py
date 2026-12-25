# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import io
import math
import multiprocessing
import signal
import sys
import time
from collections.abc import Sequence
from multiprocessing import Process

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis._settings import local_settings
from hypothesis.database import DirectoryBasedExampleDatabase, InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import hypofuzz
from hypothesis.extra.hypofuzz.bayes import BehaviorRate, FirstLookPrior
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase
from hypothesis.extra.hypofuzz.hypofuzz import (
    FuzzTarget,
    FuzzWorker,
    FuzzWorkerHub,
    _git_head,
    _start_worker,
    worker_identity,
)

from tests.hypofuzz.common import (
    WAIT,
    collect,
    setup_test_code,
    wait_for,
    write_test_for_this_process,
)

test_code = """
@given(st.integers())
def test_a(n):
    pass

@given(st.integers())
def test_b():
    pass

@given(st.integers())
def test_c():
    pass
"""


def start_worker(manager, *, pytest_args, nodeids: Sequence[str] = ()) -> None:
    shared_state = manager.dict()
    shared_state["hub_state"] = manager.dict()
    shared_state["hub_state"]["nodeids"] = list(nodeids)
    shared_state["worker_state"] = manager.dict()
    shared_state["worker_state"]["nodeids"] = manager.dict()
    shared_state["worker_state"]["valid_nodeids"] = manager.list()
    shared_state["worker_state"]["current_lifetime"] = 0.0
    shared_state["worker_state"]["expected_lifetime"] = 0.0
    process = Process(
        target=_start_worker,
        kwargs={"pytest_args": pytest_args, "shared_state": shared_state},
    )
    process.start()
    return (process, shared_state)


def test_workers(tmp_path):
    test_dir, _db_dir = setup_test_code(tmp_path, test_code)

    with multiprocessing.Manager() as manager:
        process, shared_state = start_worker(manager, pytest_args=[str(test_dir)])
        assert shared_state["hub_state"]["nodeids"] == []

        shared_state["hub_state"]["nodeids"] = ["test_a.py::test_a"]
        wait_for(
            lambda: shared_state["worker_state"]["valid_nodeids"]
            == ["test_a.py::test_a"],
            interval=0.01,
        )
        assert shared_state["worker_state"]["current_lifetime"] > 0.0

        process.kill()
        process.join()


def test_hub_shuts_down_workers_cleanly(tmp_path):
    # Regression test for Zac-HD/hypofuzz#246: when the hub finishes a full exploration pass
    # (here, triggered by an always-failing test), it must signal workers to
    # exit before tearing down the Manager. Otherwise workers crash with
    # BrokenPipeError / FileNotFoundError on their next shared_state access.
    code = """
@given(st.integers())
def test_always_fails(n):
    assert False
"""
    test_dir, _db_dir = setup_test_code(tmp_path, code)

    hub = FuzzWorkerHub(
        nodeids=["test_a.py::test_always_fails"],
        pytest_args=[str(test_dir)],
        n_processes=1,
    )
    hub._rebalance_interval = 0.5
    hub.start()

    assert hub.processes
    for process in hub.processes:
        assert process.exitcode == 0, (
            f"worker exited with code {process.exitcode} (likely crashed on "
            f"shared_state access after Manager shutdown)"
        )


def test_worker_writes_worker_identity(tmp_path):
    test_dir, db_dir = setup_test_code(tmp_path, test_code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    with multiprocessing.Manager() as manager:
        process, _shared_state = start_worker(manager, pytest_args=[str(test_dir)])

        wait_for(lambda: len(list(db.worker_uuids.fetch())) > 0, interval=0.01)
        uuid = next(iter(db.worker_uuids.fetch()))
        wait_for(lambda: db.worker_identities.fetch(uuid) is not None, interval=0.01)

        process.kill()
        process.join()


def test_each_worker_has_its_own_uuid(tmp_path):
    test_dir, db_dir = setup_test_code(tmp_path, test_code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    with multiprocessing.Manager() as manager:
        workers = [start_worker(manager, pytest_args=[str(test_dir)]) for _ in range(2)]
        try:
            wait_for(lambda: len(list(db.worker_uuids.fetch())) == 2, interval=0.01)
        finally:
            for process, _shared_state in workers:
                process.kill()
                process.join()


def ignore_sigterm(started):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    started.set()
    time.sleep(WAIT)


def test_hub_kills_workers_which_do_not_stop():
    started = multiprocessing.Event()
    process = Process(target=ignore_sigterm, args=(started,))
    process.start()
    assert started.wait(WAIT)

    hub = FuzzWorkerHub(nodeids=[], pytest_args=[], n_processes=1)
    hub.processes = [process]
    # as if the Manager has already gone away
    hub.shared_states = [{}]
    hub._shutdown_workers()
    assert process.exitcode == -signal.SIGKILL


class VersionInfo(tuple):
    @property
    def releaselevel(self):
        return self[3]


@pytest.mark.parametrize(
    "version, expected",
    [((3, 14, 1, "final", 0), "3.14.1"), ((3, 15, 0, "beta", 2), "3.15.0.beta.2")],
)
def test_worker_identity(monkeypatch, version, expected):
    cgroup = "0::/kubepods/burstable/pod1234/abcdef\n"
    with monkeypatch.context() as patch:
        patch.setattr(hypofuzz, "open", lambda *_, **__: io.StringIO(cgroup), False)
        patch.setattr(sys, "version_info", VersionInfo(version))
        identity = worker_identity.__wrapped__()
    assert identity.python_version == expected
    assert identity.container_id == "abcdef"
    assert identity.git_hash == _git_head()


WORKER_LOOP_CODE = """
import pytest
from hypothesis import given, strategies as st

@given(st.integers())
def test_passes(n):
    pass

@given(st.integers())
def test_fails(n):
    assert False

@given(st.integers())
def test_skips(n):
    pytest.skip("not today")

@pytest.fixture
def broken():
    raise ValueError

@given(st.integers())
def test_broken_fixture(broken, n):
    pass

@pytest.fixture
def skipping():
    pytest.skip("not today")

@given(st.integers())
def test_skipping_fixture(skipping, n):
    pass
"""


class Hub(dict):
    """
    The hub's side of the shared state. It takes away test_passes after the
    worker has fuzzed nothing else for a while, and then stops the worker.
    """

    def __init__(self, worker_state, nodeids):
        self.worker_state = worker_state
        self.nodeids = nodeids
        self.only_passes = 0

    def __getitem__(self, key):
        assert key == "nodeids"
        valid = self.worker_state.get("valid_nodeids")
        self.only_passes += valid == self.nodeids[:1]
        return [] if self.only_passes >= 3 else self.nodeids

    def get(self, key, default):
        assert key == "shutdown"
        return self.worker_state.get("valid_nodeids") == []


def test_worker_loop(tmp_path, monkeypatch):
    path = write_test_for_this_process(tmp_path, WORKER_LOOP_CODE)
    monkeypatch.chdir(tmp_path)
    names = [
        "passes",
        "fails",
        "skips",
        "broken_fixture",
        "skipping_fixture",
    ]
    worker_state = {"nodeids": {}}
    hub_state = Hub(worker_state, [f"{path.name}::test_{name}" for name in names])
    worker = FuzzWorker(
        pytest_args=[path.name],
        shared_state={"hub_state": hub_state, "worker_state": worker_state},
    )
    with local_settings(settings(database=InMemoryExampleDatabase())):
        worker.start()

    assert not worker.targets
    targets = {
        nodeid.removeprefix(f"{path.name}::test_"): target
        for nodeid, target in worker.dropped_targets.items()
    }
    assert targets.keys() == set(names)
    assert targets["passes"].provider.ninputs > 100
    assert targets["fails"].has_found_failure
    assert targets["skips"].skipped_dynamically
    assert targets["broken_fixture"].failed_fatally
    assert targets["skipping_fixture"].skipped_dynamically
    assert worker_state["nodeids"].keys() == set(hub_state.nodeids)


def worker_with_targets(n):
    @given(st.integers())
    def test(x):
        pass

    worker = FuzzWorker(pytest_args=[], shared_state={})
    database = HypofuzzDatabase(InMemoryExampleDatabase())
    for i in range(n):
        target = FuzzTarget.from_hypothesis_test(test, database=database)
        worker.targets[f"test_{i}"] = target
    return worker, list(worker.targets.values())


def prefer(target):
    # a posterior so optimistic that we'd choose this target over any other
    target.rate = BehaviorRate(prior_behaviors=1e9)


def test_worker_commits_to_its_target():
    worker, (a, b) = worker_with_targets(2)
    prefer(a)
    assert worker._choose_target() is a
    worker._switch_to_target(a)
    assert worker._switch_cost.seconds > 0

    # b now looks far better, but we only just switched to a
    prefer(b)
    a.rate = BehaviorRate()
    assert worker._choose_target() is a
    # ...until we've fuzzed it for long enough
    worker._choose_target_at = -math.inf
    assert worker._choose_target() is b


def test_worker_leaves_a_target_which_stops_being_valid():
    worker, (a, b) = worker_with_targets(2)
    prefer(a)
    worker._switch_to_target(worker._choose_target())
    a.failed_fatally = True
    assert worker._choose_target() is b


def committed_for(*, switch_cost, age):
    worker, targets = worker_with_targets(2)
    worker._switch_cost.update(switch_cost)
    for target in targets:
        target.rate.update(behaviors=0, seconds=age)
    worker._choose_target()
    return worker._choose_target_at - time.perf_counter()


def test_worker_commits_for_longer_after_expensive_switches():
    cheap = committed_for(switch_cost=0.01, age=100)
    expensive = committed_for(switch_cost=1.0, age=100)
    assert cheap == pytest.approx(1.0, abs=0.1)
    assert expensive == pytest.approx(10.0, abs=0.1)


def test_worker_commits_for_longer_as_the_campaign_ages():
    young = committed_for(switch_cost=1.0, age=4)
    old = committed_for(switch_cost=1.0, age=10_000)
    assert young == pytest.approx(2.0, abs=0.1)
    assert old == pytest.approx(100.0, abs=0.1)


def test_worker_commits_for_longer_than_the_switch_takes():
    assert committed_for(switch_cost=1.0, age=0) == pytest.approx(
        1.0 + hypofuzz.MIN_COMMITMENT, abs=0.1
    )
    assert committed_for(switch_cost=0.0, age=0) == pytest.approx(
        hypofuzz.MIN_COMMITMENT, abs=0.1
    )


def test_cost_of_switching_does_not_choose_between_new_targets():
    worker, targets = worker_with_targets(3)
    # more than we would commit for, so a target we had to pay it for would
    # be worth nothing - but we have to pay it whichever we choose.
    worker._switch_cost.update(5.0)
    chosen = set()
    for _ in range(100):
        worker._choose_target_at = -math.inf
        chosen.add(id(worker._choose_target()))
    assert chosen == {id(target) for target in targets}


def test_commitment_follows_the_age_of_the_target_we_are_on():
    worker, (a, b) = worker_with_targets(2)
    worker._switch_to_target(a)
    worker._switch_cost.seconds = 1.0
    a.rate.update(behaviors=0, seconds=400)
    b.rate.update(behaviors=0, seconds=4)
    worker._choose_target_at = -math.inf
    worker._choose_target()
    assert worker._choose_target_at - time.perf_counter() == pytest.approx(20, abs=0.1)


def choices_between_equal_targets(*, switch_cost):
    worker, (a, b) = worker_with_targets(2)
    worker._switch_to_target(a)
    worker._switch_cost.seconds = switch_cost
    chosen = []
    for _ in range(200):
        worker._choose_target_at = -math.inf
        # identical evidence for each, so only the cost of switching differs
        a.rate, b.rate = BehaviorRate(), BehaviorRate()
        for rate in (a.rate, b.rate):
            rate.update(behaviors=1000, seconds=1000)
        chosen.append(worker._choose_target())
    return chosen.count(a)


def test_worker_does_not_switch_for_a_marginal_gain():
    # switching would take a third of the time we'd then commit for
    assert choices_between_equal_targets(switch_cost=100.0) > 190


def test_worker_switches_freely_when_it_costs_nothing():
    assert 60 < choices_between_equal_targets(switch_cost=0.0) < 140


def test_target_rate_follows_what_fuzzing_finds():
    _, (target,) = worker_with_targets(1)
    target._enter_fixtures()
    for _ in range(50):
        target.run_one()
    prior = FirstLookPrior()
    target.update_rate(prior)
    assert target.age == target.provider.elapsed_time_mutated > 0
    # we learn what to expect of other targets, but only from our first look
    assert prior.seconds == FirstLookPrior().seconds + target.age
    seconds = prior.seconds
    for _ in range(50):
        target.run_one()
    target.update_rate(prior)
    assert prior.seconds == seconds


def test_worker_tries_new_targets_before_exhausting_the_first():
    worker, (a, *_) = worker_with_targets(20)
    worker._switch_to_target(a)
    # a found a lot at first, and is still finding some
    worker._prior.update(behaviors=50, seconds=0.25)
    a.rate.update(behaviors=50, seconds=0.25)
    a.rate.update(behaviors=5, seconds=1)
    chosen = []
    for _ in range(100):
        worker._choose_target_at = -math.inf
        chosen.append(worker._choose_target())
    assert chosen.count(a) < 20


def test_worker_stops_a_step_once_its_commitment_ends():
    (collected,) = collect("""
        import time

        @given(st.none())
        def test_slow(_):
            time.sleep(0.1)
        """).fuzz_targets
    hub_state = {"nodeids": [collected.nodeid]}
    worker = FuzzWorker(
        pytest_args=[],
        shared_state={"hub_state": hub_state, "worker_state": {"nodeids": {}}},
    )
    worker.worker_start = time.perf_counter()
    worker.collected_targets = {collected.nodeid: collected}
    worker.step()
    (target,) = worker.targets.values()
    assert 1 <= target.provider.ninputs < 20
    target._exit_fixtures()
