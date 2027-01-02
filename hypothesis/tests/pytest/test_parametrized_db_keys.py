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
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.internal.escalation import current_pytest_item
from hypothesis.internal.reflection import function_digest

class RecordingDatabase(InMemoryExampleDatabase):
    def fetch(self, key):
        if len(key) == 48:  # i.e. not the key plus a suffix
            item = current_pytest_item.value_in_any_thread
            untagged = function_digest(item.obj.hypothesis.inner_test)
            with Path("keys.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps([item.name, key.hex(), key == untagged]) + "\\n")
        yield from super().fetch(key)

settings.register_profile("record", database=RecordingDatabase(), max_examples=1)
settings.load_profile("record")

@pytest.fixture(params=[1, 2, 3])
def param(request):
    return request.param
"""


def recorded_keys(testdir, code, *args):
    script = testdir.makepyfile(RECORD_KEYS + code)
    path = Path(str(testdir.tmpdir)) / "keys.jsonl"
    path.unlink(missing_ok=True)
    # in a subprocess, because we load a settings profile
    assert testdir.runpytest_subprocess(script, *args).ret == 0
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
    assert len(keys) == len({key for _, key, _ in keys}) == 3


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
    assert len(keys) == len({key for _, key, _ in keys}) == 3


def test_db_keys_for_inherited_tests_are_unique(testdir):
    code = """
class TestParent:
    @settings(suppress_health_check=[HealthCheck.differing_executors])
    @given(st.none())
    def test(self, x):
        pass

class TestParametrized(TestParent):
    @pytest.fixture(autouse=True)
    def use_param(self, param):
        pass

class TestChild(TestParent):
    pass

class TestOverrides(TestParent):
    @given(st.none())
    def test(self, x):
        assert x is None
"""
    keys = recorded_keys(testdir, code)
    assert len(keys) == len({key for _, key, _ in keys}) == 6
    # and they don't depend on which other tests we run
    parent, *_, child, overrides = keys
    for name, expected in [
        ("TestParent", parent),
        ("TestChild", child),
        ("TestOverrides", overrides),
    ]:
        assert recorded_keys(testdir, code, "-k", name) == [expected]


def test_db_key_is_unchanged_for_tests_which_are_not_shared(testdir):
    code = """
class TestParent:
    @given(st.none())
    def test(self, x):
        pass

@given(st.none())
def test(x):
    pass
"""
    keys = recorded_keys(testdir, code)
    assert [untagged for *_, untagged in keys] == [True, True]


def test_db_key_of_nested_test_does_not_depend_on_the_outer_test(testdir):
    code = """
@given(st.none())
def nested(x):
    pass

@pytest.mark.parametrize("n", [1, 2])
@settings(suppress_health_check=[HealthCheck.nested_given])
@given(x=st.none())
def test(n, x):
    nested()
"""
    keys = {key for _, key, _ in recorded_keys(testdir, code)}
    assert len(keys) == 3  # one for each parameter, and one for nested


def test_db_keys_are_unique_if_called_from_another_thread(testdir):
    # as pytest-run-parallel does
    testdir.makeconftest("""
import threading

def pytest_pyfunc_call(pyfuncitem):
    kwargs = {"n": pyfuncitem.funcargs["n"]}
    thread = threading.Thread(target=pyfuncitem.obj, kwargs=kwargs)
    thread.start()
    thread.join()
    return True
""")
    code = """
@pytest.mark.parametrize("n", [1, 2, 3])
@given(x=st.none())
def test(n, x):
    pass
"""
    keys = recorded_keys(testdir, code)
    assert len(keys) == len({key for _, key, _ in keys}) == 3
