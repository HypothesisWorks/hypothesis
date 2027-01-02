# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for the hypofuzz library."""

import os
import subprocess
import sys

import pytest

from hypothesis.database import DirectoryBasedExampleDatabase
from hypothesis.extra.hypofuzz.database import FailureState, HypofuzzDatabase

from tests.hypofuzz.common import (
    BASIC_TEST_CODE,
    WAIT,
    check_serves_frontend,
    dashboard,
    setup_test_code,
    wait_for_test_key,
)


@pytest.mark.parametrize("numprocesses", [1])  # consider multiprocess someday?
def test_end_to_end(tmp_path, numprocesses):
    test_code = """
    from hypothesis import given, settings, strategies as st
    from hypothesis.database import InMemoryExampleDatabase

    settings.register_profile("ephemeral", settings(database=InMemoryExampleDatabase()))
    settings.load_profile("ephemeral")

    n = st.integers(0, 127)

    @given(a=n, b=n, c=n)
    def test(a, b, c):
        # Expected number of cases to find this is (128**3)/2 using random search,
        # but with fuzzing is about (128 + 2*128 * 3*128)/2, many many times faster.
        # Our heuristics only complicated that a bit, but it's still only going to
        # work as a e2e test if the coverage guidance is working.
        if a == 3:
            if b == 4:
                assert c != 5
    """

    test_dir, _db_dir = setup_test_code(tmp_path, test_code)
    with dashboard(test_path=test_dir, numprocesses=numprocesses) as dash:
        check_serves_frontend(dash.port)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="we only check on 3.12+")
def test_raises_without_debug_ranges(tmp_path):
    test_dir, _db_dir = setup_test_code(tmp_path, BASIC_TEST_CODE)

    process = subprocess.run(
        [
            "hypothesis",
            "fuzz",
            "--numprocesses",
            "1",
            "--no-dashboard",
            "--",
            test_dir,
        ],
        env=os.environ | {"PYTHONNODEBUGRANGES": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    assert process.returncode == 1
    assert "The current python interpreter lacks position information" in process.stderr


def test_can_detect_in_hypofuzz_run(tmp_path):
    code = """
    @pytest.mark.skipif(in_hypofuzz_run(), reason="uses hypofuzz")
    @given(st.integers())
    def test_is_not_collected(n):
        pass
    """
    test_dir, _db_dir = setup_test_code(tmp_path, code)

    process = subprocess.run(
        [
            "hypothesis",
            "fuzz",
            "--numprocesses",
            "1",
            "--no-dashboard",
            "--",
            test_dir,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )

    print(process.stdout)
    print(process.stderr)

    assert process.returncode == 2
    assert "no Hypothesis tests found" in process.stdout


def test_exits_once_no_test_is_left_to_fuzz(tmp_path):
    test_dir, db_dir = setup_test_code(
        tmp_path,
        """
        @given(st.integers())
        def test_a(n):
            pytest.skip("not today")
        """,
    )
    result = subprocess.run(
        ["hypothesis", "fuzz", "-n", "1", "--no-dashboard", "--", str(test_dir)],
        capture_output=True,
        encoding="utf-8",
        timeout=WAIT,
    )
    assert result.returncode == 1
    assert (
        "Nothing left to fuzz: every test has failed or been skipped." in result.stderr
    )

    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    key = wait_for_test_key(db)
    # a skip is saved like a failure, and the dashboard shows it as skipped
    (choices,) = db.failures(state=FailureState.SHRUNK).fetch(key)
    skip = db.failure_observations(state=FailureState.SHRUNK).fetch(key, choices)
    assert "Skip" in skip.status_reason
    assert "not today" in skip.metadata.traceback


def test_settings_from_conftest(tmp_path):
    # Each time we collect tests we run conftest.py again. If that was in the same
    # process as before then the test would still have the previous database.
    (tmp_path / "conftest.py").write_text(
        """
from hypothesis import settings
from hypothesis.database import DirectoryBasedExampleDatabase

class Database(DirectoryBasedExampleDatabase):
    # as for a database which contains a connection
    __eq__ = object.__eq__
    __hash__ = object.__hash__

settings.register_profile("fuzz", database=Database("examples"))
settings.load_profile("fuzz")
""",
        encoding="utf-8",
    )
    (tmp_path / "test_a.py").write_text(
        """
from hypothesis import given, strategies as st

@given(st.integers())
def test_a(n):
    assert False
""",
        encoding="utf-8",
    )
    result = subprocess.run(
        ["hypothesis", "fuzz", "-n", "1", "--no-dashboard"],
        capture_output=True,
        encoding="utf-8",
        timeout=WAIT,
        cwd=tmp_path,
    )
    assert (
        "Nothing left to fuzz: every test has failed or been skipped." in result.stderr
    )


def test_dashboard_only_exits_if_collection_fails(tmp_path):
    result = subprocess.run(
        ["hypothesis", "fuzz", "--dashboard-only", "--", str(tmp_path)],
        capture_output=True,
        encoding="utf-8",
        timeout=WAIT,
    )
    assert result.returncode == 1
    assert "pytest didn't collect any tests" in result.stdout
