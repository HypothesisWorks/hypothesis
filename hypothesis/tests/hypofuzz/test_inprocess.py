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

from hypothesis.extra.hypofuzz.dashboard.models import DashboardEventType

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

# InProcessFuzzer sets global state, such as the settings profile and the
# dashboard's tests, so we run it in a subprocess.
SCRIPT = """
import json
import sys
import time

from hypothesis.extra.hypofuzz.dashboard import state
from hypothesis.extra.hypofuzz.inprocess import InProcessFuzzer

messages = []
fuzzer = InProcessFuzzer(
    [sys.argv[1], "-p", "no:cacheprovider"], send=messages.append
)
fuzzer.start()
fuzzer.connect()
fuzzer.step(budget=0.01)
while not all(
    target.has_found_failure or target.provider.ninputs > 200
    for target in fuzzer.worker.targets.values()
):
    fuzzer.step(budget=0.01)
# outside of emscripten, the database writes from a background thread
while not state.TESTS["test_a.py::test_fails"].failures:
    time.sleep(0.01)
overview, messages[:] = list(messages), []

fuzzer.connect("test_a.py::test_fails")
print(json.dumps({
    "overview": overview,
    "test": messages,
    "collection_status": fuzzer.api("collection_status/"),
    "available_patches": fuzzer.api("available_patches/"),
    "patches": fuzzer.api("patches/test_a.py::test_fails"),
}))
"""


def events_by_type(messages):
    events = defaultdict(list)
    for message in map(json.loads, messages):
        events[DashboardEventType(message["type"])].append(message)
    return events


def test_inprocess_fuzzer(tmp_path):
    (tmp_path / "test_a.py").write_text(TEST_CODE, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT, "test_a.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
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

    test = events_by_type(output["test"])
    (tests,) = test[DashboardEventType.ADD_TESTS]
    (failing,) = tests["tests"]
    assert failing["nodeid"] == "test_a.py::test_fails"
    assert failing["failures"]
    assert {e["observation_type"] for e in test[DashboardEventType.ADD_OBSERVATIONS]} == {
        "rolling",
        "corpus",
    }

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
