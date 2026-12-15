# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import json
import subprocess
import sys
from collections import defaultdict

import pytest

from hypothesis.extra.hypofuzz.dashboard.models import DashboardEventType
from hypothesis.extra.hypofuzz.hypofuzz import assign_nodeids

TEST_CODE = """
from hypothesis import given, settings, strategies as st
from hypothesis.database import InMemoryExampleDatabase

settings.register_profile("in-memory", database=InMemoryExampleDatabase())
settings.load_profile("in-memory")

@given(st.integers())
def test_passes(n):
    if n > 100:
        pass

@given(st.lists(st.integers()))
def test_fails(ls):
    assert sum(ls) < 1000

@settings(database=None)
@given(st.integers())
def test_not_collected(n):
    pass
"""

# The dashboard sets global state, such as the settings profile and its tests,
# so we run it in a subprocess. A worker fuzzes alongside it, sharing only the
# database, as they do when HypoFuzz runs in a browser.
SCRIPT = """
import asyncio
import json
import sys

from hypothesis.extra.hypofuzz.dashboard import state
from hypothesis.extra.hypofuzz.dashboard.inprocess import InProcessDashboard
from hypothesis.extra.hypofuzz.hypofuzz import FuzzWorker, assign_nodeids

FAILS = "test_a.py::test_fails"

async def main():
    pytest_args = [sys.argv[1], "-p", "no:cacheprovider"]
    dashboard = InProcessDashboard(pytest_args)
    await dashboard.start()
    overview = []
    close = dashboard.connect(None, overview.append)

    worker = FuzzWorker(
        pytest_args=pytest_args,
        shared_state={"hub_state": {}, "worker_state": {"nodeids": {}}},
    )
    worker.setup()
    (worker.shared_state["hub_state"]["nodeids"],) = assign_nodeids(
        list(worker.collected_targets), n_workers=1
    )
    while not state.TESTS[FAILS].failures or not all(
        target.has_found_failure or target.provider.ninputs > 200
        for target in worker.targets.values()
    ):
        worker.step(budget=0.01)
        # let the dashboard hear about what the worker just saved
        await asyncio.sleep(0.01)

    close()
    await asyncio.sleep(0.01)
    count_overview = len(overview)
    test = []
    dashboard.connect(FAILS, test.append)
    unknown = []
    dashboard.connect("test_a.py::test_unknown", unknown.append)
    worker.step(budget=0.01)
    await asyncio.sleep(0.1)

    print(json.dumps({
        "overview": overview,
        "overview_after_close": len(overview) - count_overview,
        "test": test,
        "unknown": unknown,
        "collection_status": await dashboard.get("/api/collection_status/"),
        "available_patches": await dashboard.get("/api/available_patches/"),
        "patches": await dashboard.get(f"/api/patches/{FAILS}"),
    }))

asyncio.run(main())
"""


def events_by_type(messages):
    events = defaultdict(list)
    for message in map(json.loads, messages):
        events[DashboardEventType(message["type"])].append(message)
    return events


def test_inprocess_dashboard(tmp_path):
    (tmp_path / "test_a.py").write_text(TEST_CODE, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT, "test_a.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        check=True,
    )
    output = json.loads(result.stdout.splitlines()[-1])

    overview = events_by_type(output["overview"])
    (status,) = overview[DashboardEventType.SET_STATUS]
    assert status["count_tests"] == status["count_tests_loaded"] == 2
    (tests,) = overview[DashboardEventType.ADD_TESTS]
    nodeids = {"test_a.py::test_passes", "test_a.py::test_fails"}
    assert {test["nodeid"] for test in tests["tests"]} == nodeids
    assert {e["nodeid"] for e in overview[DashboardEventType.ADD_REPORTS]} == nodeids
    assert {e["nodeid"] for e in overview[DashboardEventType.ADD_FAILURES]} == {
        "test_a.py::test_fails"
    }
    # the overview page doesn't want observations
    assert not overview[DashboardEventType.ADD_OBSERVATIONS]
    assert output["overview_after_close"] == 0

    test = events_by_type(output["test"])
    (tests,) = test[DashboardEventType.ADD_TESTS]
    (failing,) = tests["tests"]
    assert failing["nodeid"] == "test_a.py::test_fails"
    assert failing["failures"]
    assert {
        e["observation_type"] for e in test[DashboardEventType.ADD_OBSERVATIONS]
    } == {"rolling", "corpus"}
    assert not output["unknown"]

    assert {
        status["nodeid"]: status["status"]
        for status in json.loads(output["collection_status"])
    } == {
        "test_a.py::test_passes": "collected",
        "test_a.py::test_fails": "collected",
        "test_a.py::test_not_collected": "not_collected",
    }
    assert "test_a.py::test_fails" in json.loads(output["available_patches"])
    assert "@example(ls=" in json.loads(output["patches"])["failing"]


@pytest.mark.parametrize("n_tests", [0, 1, 5, 10, 11, 50])
@pytest.mark.parametrize("n_workers", [1, 2, 3, 8])
def test_assign_nodeids(n_tests, n_workers):
    nodeids = [f"test_{i}" for i in range(n_tests)]
    assignments = assign_nodeids(nodeids, n_workers=n_workers)
    assert len(assignments) == n_workers
    # every test is fuzzed by some worker
    assert set().union(*assignments) == set(nodeids)
    # and every worker has enough to prioritize between
    assert all(len(assigned) >= min(n_tests, 10) for assigned in assignments)
    if n_tests <= 10:
        assert all(assigned == set(nodeids) for assigned in assignments)
