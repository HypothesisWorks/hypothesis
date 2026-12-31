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
from pathlib import Path

import pytest

from hypothesis import HealthCheck, given, settings, strategies as st

DB_KEY_TESTCASE = """
from hypothesis import settings, given
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.strategies import booleans
import pytest

DB = InMemoryExampleDatabase()


@settings(database=DB)
@given(booleans())
@pytest.mark.parametrize("hi", (1, 2, 3))
@pytest.mark.xfail()
def test_dummy_for_parametrized_db_keys(hi, i):
    assert Fail  # Test *must* fail for it to end up the database anyway


def test_DB_keys_for_parametrized_test():
    assert sum(1 for values in DB.data.values() if values) == 3
"""


def test_db_keys_for_parametrized_tests_are_unique(testdir):
    script = testdir.makepyfile(DB_KEY_TESTCASE)
    testdir.runpytest(script).assert_outcomes(xfailed=3, passed=1)


@pytest.fixture(params=["a", "b"])
def fixt(request):
    return request.param


class TestNoDifferingExecutorsHealthCheck:
    # Regression test for https://github.com/HypothesisWorks/hypothesis/issues/3733

    @given(x=st.text())
    @pytest.mark.parametrize("i", range(2))
    def test_method(self, x, i):
        pass

    @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(x=st.text())
    def test_method_fixture(self, x, fixt):
        pass


MANY_PARAMETERS_TESTCASE = """
from hypothesis import given, settings, strategies as st
import pytest


@pytest.mark.parametrize("n", range(1100))
@settings(derandomize=True)
@given(st.none())
def test_many_parameters(n, x):
    pass
"""


def test_can_parametrize_over_many_values(testdir):
    # Regression test for https://github.com/HypothesisWorks/hypothesis/issues/5020
    script = testdir.makepyfile(MANY_PARAMETERS_TESTCASE)
    testdir.runpytest(script).assert_outcomes(passed=1100)


RECORD_KEYS = """
import json
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings, strategies as st
from hypothesis.internal.reflection import function_digest

@pytest.fixture(autouse=True)
def record_key(request):
    yield
    key = function_digest(request.node.obj.hypothesis.inner_test).hex()
    with Path("keys.jsonl").open("a", encoding="utf-8") as f:
        f.write(json.dumps([request.node.name, key]) + "\\n")

@pytest.fixture(params=[1, 2, 3])
def param(request):
    return request.param
"""


def recorded_keys(testdir, code, *args):
    script = testdir.makepyfile(RECORD_KEYS + code)
    path = Path(str(testdir.tmpdir)) / "keys.jsonl"
    path.unlink(missing_ok=True)
    assert testdir.runpytest(script, *args).ret == 0
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


@pytest.mark.parametrize(
    "suppressed",
    [
        "HealthCheck.function_scoped_fixture",
        "HealthCheck.function_scoped_fixture, HealthCheck.differing_executors",
    ],
)
def test_db_keys_for_parametrized_fixtures_are_unique(testdir, suppressed):
    code = f"""
@settings(suppress_health_check=[{suppressed}])
@given(st.none())
def test(param, x):
    pass
"""
    keys = recorded_keys(testdir, code)
    assert len(keys) == len({key for _, key in keys}) == 3


def test_db_keys_for_pytest_generate_tests_are_unique(testdir):
    code = """
def pytest_generate_tests(metafunc):
    if "n" in metafunc.fixturenames:
        metafunc.parametrize("n", [1, 2, 3])

@given(x=st.none())
def test(n, x):
    pass
"""
    keys = recorded_keys(testdir, code)
    assert len(keys) == len({key for _, key in keys}) == 3


def test_db_key_does_not_depend_on_parametrized_sibling_class(testdir):
    code = """
class Base:
    @given(st.none())
    def test(self, x):
        pass

class TestParametrized(Base):
    @pytest.fixture(autouse=True)
    def use_param(self, param):
        pass

class TestPlain(Base):
    pass
"""
    *parametrized, plain = recorded_keys(testdir, code)
    assert len({key for _, key in [*parametrized, plain]}) == 4
    assert recorded_keys(testdir, code, "-k", "TestPlain") == [plain]
