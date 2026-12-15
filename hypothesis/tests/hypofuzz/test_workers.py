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
import os
import signal
import sys
import time
from multiprocessing import Process
from pathlib import Path

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis._settings import local_settings
from hypothesis.database import (
    BackgroundWriteDatabase,
    DirectoryBasedExampleDatabase,
    InMemoryExampleDatabase,
    MultiplexedDatabase,
)
from hypothesis.extra.hypofuzz import hypofuzz
from hypothesis.extra.hypofuzz.bayes import BehaviorRate, FirstLookPrior
from hypothesis.extra.hypofuzz.database import (
    FailureState,
    HypofuzzDatabase,
    test_keys_key,
)
from hypothesis.extra.hypofuzz.hypofuzz import (
    FailedFatally,
    FuzzTarget,
    FuzzWorker,
    _git_head,
    _start_worker,
    _stop_processes,
    run_workers,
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


def start_worker(*, pytest_args):
    process = Process(target=_start_worker, kwargs={"pytest_args": pytest_args})
    process.start()
    return process


def test_workers_stop_once_nothing_is_left_to_fuzz(tmp_path):
    code = """
@given(st.integers())
def test_always_fails(n):
    assert False
"""
    test_dir, db_dir = setup_test_code(tmp_path, code)
    run_workers([str(test_dir)], n_processes=2)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    (key,) = db.fetch(test_keys_key)
    assert len(list(db.failures(state=FailureState.SHRUNK).fetch(key))) == 1
    assert not list(db.failures(state=FailureState.UNSHRUNK).fetch(key))


def start_worker_and_die(pytest_args):
    start_worker(pytest_args=pytest_args)
    os.kill(os.getpid(), signal.SIGKILL)


def test_workers_stop_if_their_parent_is_killed(tmp_path):
    test_dir, db_dir = setup_test_code(tmp_path, test_code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    process = Process(target=start_worker_and_die, args=([str(test_dir)],))
    process.start()
    process.join()
    uuid = wait_for(lambda: list(db.worker_uuids.fetch()), interval=0.01)[0]
    pid = wait_for(lambda: db.worker_identities.fetch(uuid), interval=0.01).pid

    def stopped():
        # if nothing reaps orphans here, then it's left as a zombie
        try:
            stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
        except OSError:
            return True
        return stat.rpartition(")")[2].split()[0] == "Z"

    wait_for(stopped, interval=0.01)


def test_worker_writes_worker_identity(tmp_path):
    test_dir, db_dir = setup_test_code(tmp_path, test_code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    process = start_worker(pytest_args=[str(test_dir)])

    wait_for(lambda: len(list(db.worker_uuids.fetch())) > 0, interval=0.01)
    uuid = next(iter(db.worker_uuids.fetch()))
    wait_for(lambda: db.worker_identities.fetch(uuid) is not None, interval=0.01)

    process.kill()
    process.join()


def test_each_worker_has_its_own_uuid(tmp_path):
    test_dir, db_dir = setup_test_code(tmp_path, test_code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    workers = [start_worker(pytest_args=[str(test_dir)]) for _ in range(2)]
    try:
        wait_for(lambda: len(list(db.worker_uuids.fetch())) == 2, interval=0.01)
    finally:
        for process in workers:
            process.kill()
            process.join()


def test_worker_saves_its_progress_when_terminated(tmp_path):
    test_dir, db_dir = setup_test_code(tmp_path, test_code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    process = start_worker(pytest_args=[str(test_dir)])

    def progress():
        return [p for key in db.fetch(test_keys_key) for p in db.progress.fetch(key)]

    wait_for(lambda: any(p.total_seconds for p in progress()), interval=0.01)
    process.terminate()
    process.join(WAIT)
    assert process.exitcode == 1
    assert progress()
    assert not any(p.committed_seconds for p in progress())
    # and this was not mistaken for a failure of the test
    for key in db.fetch(test_keys_key):
        for state in FailureState:
            assert not list(db.failures(state=state).fetch(key))


def ignore_sigterm(started):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    started.set()
    time.sleep(WAIT)


def test_kills_workers_which_do_not_stop():
    started = multiprocessing.Event()
    process = Process(target=ignore_sigterm, args=(started,))
    process.start()
    assert started.wait(WAIT)

    _stop_processes([process])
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


def test_worker_loop(tmp_path, monkeypatch):
    path = write_test_for_this_process(tmp_path, WORKER_LOOP_CODE)
    monkeypatch.chdir(tmp_path)
    worker = FuzzWorker(pytest_args=[path.name])
    with local_settings(settings(database=InMemoryExampleDatabase())):
        worker.setup()
        targets = {
            nodeid.removeprefix(f"{path.name}::test_"): target
            for nodeid, target in worker.targets.items()
        }
        while (
            worker.valid_targets != [targets["passes"]]
            or targets["passes"].provider.ninputs <= 100
        ):
            worker.step()

    assert targets["fails"].has_found_failure
    assert targets["skips"].skipped_dynamically
    assert targets["broken_fixture"].failed_fatally
    assert targets["skipping_fixture"].skipped_dynamically


class SlowDatabase(InMemoryExampleDatabase):
    def save(self, key, value):
        time.sleep(0.02)
        super().save(key, value)


def test_worker_finishes_writing_before_it_exits(tmp_path, monkeypatch):
    code = """
import pytest
from hypothesis import given, strategies as st

@given(st.integers())
def test_skips(n):
    pytest.skip()
"""
    path = write_test_for_this_process(tmp_path, code)
    monkeypatch.chdir(tmp_path)
    database = SlowDatabase()
    with local_settings(settings(database=database)):
        FuzzWorker(pytest_args=[path.name]).start()
    # read this directly, since fetching from the worker's database would wait
    saved = {key: set(values) for key, values in database.data.items()}
    time.sleep(0.5)
    assert database.data == saved
    db = HypofuzzDatabase(database)
    (key,) = db.fetch(test_keys_key)
    shrunk = FailureState.SHRUNK
    (choices,) = db.failures(state=shrunk).fetch(key)
    assert db.failure_observations(state=shrunk).fetch(key, choices) is not None
    (progress,) = db.progress.fetch(key)
    assert not progress.committed_seconds


class FailingDatabase(InMemoryExampleDatabase):
    def save(self, key, value):
        raise ConnectionError


def test_worker_finishes_writing_despite_errors(capsys, monkeypatch):
    slow = SlowDatabase()
    worker, targets = worker_with_targets(3)
    for target, db in zip(
        targets,
        [
            FailingDatabase(),
            # we have to look inside this to know when it's done
            MultiplexedDatabase(
                InMemoryExampleDatabase(), BackgroundWriteDatabase(slow)
            ),
            InMemoryExampleDatabase(),
        ],
        strict=True,
    ):
        target.database = HypofuzzDatabase(BackgroundWriteDatabase(db))
        for i in range(10):
            target.database.save(b"key", bytes([i]))
    monkeypatch.setattr(worker, "setup", lambda: None)
    monkeypatch.setattr(FuzzWorker, "valid_targets", [])
    worker.start()
    assert len(slow.data[b"key"]) == 10
    assert "ConnectionError" in capsys.readouterr().err


def worker_with_targets(n):
    @given(st.integers())
    def test(x):
        pass

    worker = FuzzWorker(pytest_args=[])
    database = HypofuzzDatabase(InMemoryExampleDatabase())
    for i in range(n):
        target = FuzzTarget.from_hypothesis_test(test, database=database)
        worker.targets[f"test_{i}"] = target
    return worker, list(worker.targets.values())


def prefer(target):
    # such good evidence that we'd choose this target over any other
    target.rate = BehaviorRate()
    target.rate.update(behaviors=1e9, seconds=1)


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
    target.update_prior(prior)
    seconds = target.rate.total_seconds
    assert seconds == target.provider.elapsed_time_mutated > 0
    assert target.pooled_rate(prior).total_seconds == seconds
    # we learn what to expect of other targets, but only from our first look
    assert prior.seconds == FirstLookPrior().seconds + seconds
    seconds = prior.seconds
    for _ in range(50):
        target.run_one()
    target.update_prior(prior)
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
    (target,) = collect("""
        import time

        @given(st.none())
        def test_slow(_):
            time.sleep(0.1)
        """).fuzz_targets
    worker = FuzzWorker(pytest_args=[])
    worker.targets = {target.nodeid: target}
    worker.step()
    assert 1 <= target.provider.ninputs < 20
    target._exit_fixtures()


def test_errors_are_only_fatal_when_fuzzing(monkeypatch):
    _, (target,) = worker_with_targets(1)
    target._enter_fixtures()

    def broken(data):
        raise RuntimeError("not the test's fault")

    monkeypatch.setattr(target.state, "_execute_once_for_engine", broken)
    with pytest.raises(RuntimeError):
        target._execute_once(target.new_conjecture_data(), fatal=False)
    assert not target.failed_fatally
    with pytest.raises(FailedFatally):
        target._execute_once(target.new_conjecture_data())
    assert target.failed_fatally
