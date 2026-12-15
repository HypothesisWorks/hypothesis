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
import multiprocessing
import signal
import sys
import time
from collections.abc import Sequence
from multiprocessing import Process

import pytest

from hypothesis import settings
from hypothesis._settings import local_settings
from hypothesis.database import DirectoryBasedExampleDatabase, InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import hypofuzz
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase
from hypothesis.extra.hypofuzz.hypofuzz import (
    FuzzWorker,
    FuzzWorkerHub,
    _git_head,
    _start_worker,
    worker_identity,
)

from tests.hypofuzz.common import (
    WAIT,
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


class Dice:
    """Alternates between the uniform and the weighted choice of target."""

    def __init__(self):
        self.rolls = 0

    def random(self):
        self.rolls += 1
        return self.rolls % 2

    def choice(self, targets):
        return targets[0]

    def choices(self, targets, *, weights, k):
        return [targets[-1]]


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
    worker.random = Dice()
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
