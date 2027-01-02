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
import subprocess

import pytest

from hypothesis.database import DirectoryBasedExampleDatabase
from hypothesis.extra.hypofuzz.database import HypofuzzDatabase, test_keys_key
from hypothesis.extra.hypofuzz.hypofuzz import FuzzWorker
from hypothesis.internal.conjecture.data import Status

from tests.hypofuzz.common import (
    assert_no_failures,
    collect,
    collect_names,
    fuzz,
    setup_test_code,
    wait_for,
    wait_for_test_key,
)


def _assert_fixtures(test_dir, db_dir):
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    with fuzz(test_dir):
        key = wait_for_test_key(db)
        wait_for(lambda key=key: len(db.reports.fetch(key)) > 0, interval=0.1)
        assert_no_failures(db, key)

    # we also check the test passes under normal pytest, to ensure we stay in sync
    # with any upstream changes.
    subprocess.run(["pytest", test_dir], check=True)


def assert_fixtures(tmp_path, code, *, test_name):
    assert collect_names(code) == {test_name}
    test_dir, db_dir = setup_test_code(tmp_path, code)
    _assert_fixtures(test_dir, db_dir)


def test_basic_fixture(tmp_path):
    code = """
    @pytest.fixture
    def a():
        return "a"

    @given(st.just(None))
    @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
    def test_a(a, _none):
        assert _none is None
        assert a == "a"
    """
    assert_fixtures(tmp_path, code, test_name="test_a")


def test_fixture_order(tmp_path):
    code = """
    @pytest.fixture
    def order(): return []

    @pytest.fixture
    def a(order): order.append("a")
    @pytest.fixture
    def b(a, order): order.append("b")
    @pytest.fixture
    def c(b, order): order.append("c")
    @pytest.fixture
    def d(c, b, order): order.append("d")
    @pytest.fixture
    def e(d, b, order): order.append("e")
    @pytest.fixture
    def f(e, order): order.append("f")
    @pytest.fixture
    def g(f, c, order): order.append("g")

    @given(st.just(None))
    @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
    def test_order(g, order, _none):
        assert _none is None
        assert order == ["a", "b", "c", "d", "e", "f", "g"], order
    """
    assert_fixtures(tmp_path, code, test_name="test_order")


def test_fixture_teardown(tmp_path):
    code = """
    from pathlib import Path

    a_active = False
    b_active = False

    @pytest.fixture
    def a():
        global a_active
        assert not a_active

        a_active = True
        with open(Path(__file__).parent / "setups", "a", encoding="utf-8") as f:
            f.write("a")
        yield "a"
        a_active = False

    @pytest.fixture
    def b():
        global b_active
        assert not b_active

        b_active = True
        yield "b"
        b_active = False

    @given(st.just(None))
    @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
    def test_a(a, _none):
        assert _none is None
        assert a == "a"

    @given(st.just(None))
    @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
    def test_b(b, _none):
        assert _none is None
        assert b == "b"
    """
    assert collect_names(code) == {"test_a", "test_b"}
    test_dir, db_dir = setup_test_code(tmp_path, code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_dir))
    with fuzz(test_dir):
        # wait for it to run both tests
        wait_for(lambda: len(list(db.fetch(test_keys_key))) == 2, interval=0.1)
        keys = list(db.fetch(test_keys_key))
        assert len(keys) == 2

        for key in keys:
            wait_for(lambda key=key: len(db.reports.fetch(key)) > 0, interval=0.1)
        # each test must keep working when the worker comes back to it
        setups = test_dir / "setups"
        wait_for(
            lambda: setups.exists() and len(setups.read_text(encoding="utf-8")) >= 3,
            timeout=30,
            interval=0.1,
        )
        for key in keys:
            assert_no_failures(db, key)


def test_scoped_fixtures(tmp_path):
    code = """
    @pytest.fixture(scope="session")
    def order(): return []

    @pytest.fixture
    def func(order): order.append("function")

    @pytest.fixture(scope="class")
    def cls(order): order.append("class")

    @pytest.fixture(scope="module")
    def mod(order): order.append("module")

    @pytest.fixture(scope="package")
    def pack(order): order.append("package")

    @pytest.fixture(scope="session")
    def sess(order): order.append("session")

    @given(st.just(None))
    @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
    def test_order(func, cls, mod, pack, sess, order, _none):
        assert _none is None
        assert order == ["session", "package", "module", "class", "function"]

    """
    assert_fixtures(tmp_path, code, test_name="test_order")


def test_uses_autouse_fixture(tmp_path):
    code = """
    autouse_value = None
    @pytest.fixture(autouse=True)
    def autouse():
        global autouse_value
        autouse_value = "global_autouse_value"

    @given(st.just(None))
    def test_a(_none):
        assert _none is None
        assert autouse_value == "global_autouse_value"
    """
    assert_fixtures(tmp_path, code, test_name="test_a")


def test_fixture_override(tmp_path):
    test_code = """
    @pytest.fixture
    def base():
        return "overridden"

    @given(st.just(None))
    @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
    def test_fixture_override(base, dependent, _none):
        assert _none is None
        assert base == "overridden"
        assert dependent == "overridden"
    """

    test_dir, db_dir = setup_test_code(tmp_path, test_code)

    conftest_path = test_dir / "conftest.py"
    conftest_path.write_text(
        inspect.cleandoc("""
        import pytest

        @pytest.fixture(scope="module")
        def base():
            return "root"

        @pytest.fixture
        def dependent(base):
            return base
    """),
        encoding="utf-8",
    )

    _assert_fixtures(test_dir, db_dir)


@pytest.mark.parametrize(
    "code",
    [
        """
        class TestA:
            @pytest.fixture(autouse=True)
            def setup(self):
                self.calls = getattr(self, "calls", 0) + 1

            @given(st.none())
            def test_a(self, _):
                assert self.calls == 1
        """,
        """
        import unittest

        class TestA(unittest.TestCase):
            @pytest.fixture(autouse=True)
            def setup(self):
                self.calls = getattr(self, "calls", 0) + 1

            def setUp(self):
                assert self.calls == 1

            @given(st.none())
            def test_a(self, _):
                assert self.calls == 1
        """,
        """
        class TestA:
            @staticmethod
            @given(st.none())
            def test_a(x):
                assert x is None
        """,
    ],
    ids=["autouse", "unittest", "staticmethod"],
)
def test_fixtures_and_test_share_a_fresh_instance(code):
    (target,) = collect(code).fuzz_targets
    # as if we had switched to another target and back again
    for _ in range(2):
        target._enter_fixtures()
        target.run_one()
        target._exit_fixtures()
    assert target.provider.status_counts[Status.VALID] == 2


@pytest.mark.parametrize(
    "fixture", ["tmp_path", "tmp_path_factory", "tmpdir", "tmpdir_factory"]
)
def test_temporary_directory_fixtures(fixture):
    (target,) = collect(f"""
        @pytest.fixture(autouse=True)
        def workspace({fixture}):
            if hasattr({fixture}, "mktemp"):
                return {fixture}.mktemp("workspace")
            return {fixture}

        @given(st.none())
        @settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
        def test_a(workspace, _):
            assert workspace.exists()
    """).fuzz_targets
    # as if we had switched to another target and back again
    for _ in range(2):
        target._enter_fixtures()
        target.run_one()
        target._exit_fixtures()
    assert target.provider.status_counts[Status.VALID] == 2


def test_session_fixture_can_use_tmp_path_factory(tmp_path):
    code = """
    @pytest.fixture(scope="session", autouse=True)
    def workspace(tmp_path_factory):
        return tmp_path_factory.mktemp("workspace")

    @given(st.none())
    def test_a(_):
        pass
    """
    assert_fixtures(tmp_path, code, test_name="test_a")


def test_switching_targets_only_tears_down_fixtures_which_go_out_of_scope():
    targets = collect("""
        log = []

        def logged(scope, *, autouse=False):
            @pytest.fixture(scope=scope, autouse=autouse)
            def fixture():
                log.append(f"+{scope}")
                yield
                log.append(f"-{scope}")
            return fixture

        session = logged("session", autouse=True)
        module = logged("module", autouse=True)
        cls = logged("class")
        function = logged("function")

        @pytest.mark.usefixtures("cls", "function")
        class TestA:
            @given(st.none())
            def test_a(self, _): ...

            @given(st.none())
            def test_b(self, _): ...

        @given(st.none())
        def test_c(_): ...
    """).fuzz_targets
    a, b, c = targets
    log = a.test_fn.__globals__["log"]
    worker = FuzzWorker(pytest_args=[])

    def switch_to(target):
        log.clear()
        worker._switch_to_target(target)
        target.run_one()
        assert not any(t.failed_fatally for t in targets)
        return log

    assert switch_to(a) == ["+session", "+module", "+class", "+function"]
    assert switch_to(b) == ["-function", "+function"]
    assert switch_to(c) == ["-function", "-class"]
    assert switch_to(a) == ["+class", "+function"]
    log.clear()
    a._exit_fixtures()
    assert log == ["-function", "-class", "-module", "-session"]
