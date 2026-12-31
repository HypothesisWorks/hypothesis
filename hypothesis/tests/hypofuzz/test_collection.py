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

import inspect
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from hypothesis import settings
from hypothesis._settings import local_settings
from hypothesis.database import BackgroundWriteDatabase, InMemoryExampleDatabase
from hypothesis.extra.hypofuzz.collection import (
    NO_DATABASE_MESSAGE,
    _ItemsCollector,
    collect_tests,
)

from tests.hypofuzz.common import (
    collect,
    collect_names,
    write_test_for_this_process,
)


def test_collects_autouse_fixtures():
    code = """
        @pytest.fixture(autouse=True)
        def fixture(): ...

        @given(st.none())
        def test_autouse(x): ...
        """
    assert collect_names(code) == {"test_autouse"}


def test_collects_autouse_that_uses_fixture():
    code = """
    @pytest.fixture(autouse=True)
    def myfixture(monkeypatch): ...

    @given(st.none())
    def test_autouse(): ...
    """
    assert collect_names(code) == {"test_autouse"}


def test_collects_explicit_autouse_fixture():
    # if the autouse fixture *wasn't* here, this test would not be collected
    # because of the explicit fixture. Make sure this is still true in light
    # of our special logic for autouse fixtures.
    code = """
    @pytest.fixture()
    def myfixture(): ...

    @pytest.fixture(autouse=True)
    def myautousefixture(myfixture): ...

    @given(st.none())
    def test_autouse(myfixture, x): ...
    """

    assert collect_names(code) == {"test_autouse"}


def test_collects_parameterized_tests():
    code = """
    @pytest.mark.parametrize("param", [1, 2, 3])
    @given(st.integers())
    def test_parameterized(param, n):
        pass
    """

    names = {
        (fp.test_fn.__name__, tuple(fp.extra_kwargs.items()))
        for fp in collect(code).fuzz_targets
    }
    assert names == {
        ("test_parameterized", (("param", 1),)),
        ("test_parameterized", (("param", 2),)),
        ("test_parameterized", (("param", 3),)),
    }


@pytest.mark.parametrize(
    "conditions, result",
    [
        # true expressions
        ("True", True),
        ("not False", True),
        ("'sys.version_info > (3, 0, 0)'", True),
        ([True, False], True),
        # false expressions
        ("False", False),
        ("not True", False),
        ("'sys.version_info < (3, 0, 0)'", False),
        ([False, False], False),
    ],
)
def test_skipif_collection(conditions, result):
    if isinstance(conditions, str):
        conditions = [conditions]

    decorators = "\n    ".join(
        f"@pytest.mark.skipif({c}, reason='')" for c in conditions
    )
    code = f"""
    {decorators}
    @given(st.integers())
    def test_a(n):
        pass
    """
    # if (any of) the skipif evaluated to true, we should not have collected this
    # test. Otherwise we should have.
    assert collect_names(code) == (set() if result else {"test_a"})

    # same for a module-level mark
    decorators = ", ".join(f"pytest.mark.skipif({c}, reason='')" for c in conditions)
    code = f"""
    pytestmark = {f'[{decorators}]' if len(conditions) > 1 else decorators}

    @given(st.integers())
    def test_a(n):
        pass
    """
    assert collect_names(code) == (set() if result else {"test_a"})


def test_skip_not_collected():
    code = """
    @pytest.mark.skip
    @given(st.integers())
    def test_a(n):
        pass
    """
    assert not collect_names(code)

    # same for a module-level mark
    code = """
    pytestmark = pytest.mark.skip

    @given(st.integers())
    def test_a(n):
        pass
    """
    assert not collect_names(code)


def test_collects_stateful_test():
    code = """
    names = st.text(min_size=1).filter(lambda x: "/" not in x)

    class NumberModifier(RuleBasedStateMachine):
        folders = Bundle("folders")
        files = Bundle("files")

        @initialize(target=folders)
        def init_folders(self):
            return "/"

        @rule(target=folders, parent=folders, name=names)
        def create_folder(self, parent, name):
            return f"{parent}/{name}"

        @rule(target=files, parent=folders, name=names)
        def create_file(self, parent, name):
            return f"{parent}/{name}"

    NumberModifierTest = NumberModifier.TestCase
    """
    assert collect_names(code) == {"run_state_machine"}


def test_skips_xfail():
    code = """
        @pytest.mark.xfail()
        @given(st.integers())
        def test_a(n):
            pass
        """
    assert not collect_names(code)


def test_skips_parametrized_xfail():
    code = """
        @pytest.mark.xfail
        @pytest.mark.parametrize("param", [1, 2, 3])
        @given(n=st.integers())
        def test_a(param, n):
            pass
        """
    assert not collect_names(code)


def test_collects_custom_xfail():
    code = """
        from functools import wraps

        def custom_xfail(f):
            @wraps(f)
            def wrapped(*args, **kwargs):
                try:
                    return f(*args, **kwargs)
                except Exception:
                    pass
            return wrapped

        @custom_xfail
        @given(st.integers())
        def test_a(n):
            pass
        """
    assert collect_names(code) == {"test_a"}


def test_skips_differing_database():
    code = """
        @given(st.integers())
        @settings(database=None)
        def test_a(n):
            pass
        """
    assert not collect_names(code)

    code = """
        @given(st.integers())
        @settings(database=InMemoryExampleDatabase())
        def test_a(n):
            pass
        """
    assert not collect_names(code)


def test_evaluates_only_closest_skipif(tmp_path):
    # match pytest semantics of short-circuit skipif evaluation.
    file_1 = tmp_path / "skipif_side_effect_test_1"
    file_2 = tmp_path / "skipif_side_effect_test_2"

    code = f"""
    @pytest.mark.skipif(
        \"\"\"(
            (f := open('{file_2}', 'w', encoding='utf-8')) and
            os.write(f.fileno(), b'0') and
            f.close()
        ) or True\"\"\",
        reason="",
    )
    @pytest.mark.skipif(
        \"\"\"(
            (f := open('{file_1}', 'w', encoding='utf-8')) and
            os.write(f.fileno(), b'0') and
            f.close()
        ) or True\"\"\",
        reason="",
    )
    @given(st.none())
    def test_a(a):
        pass
    """

    assert collect_names(code) == set()
    assert file_1.exists()
    assert not file_2.exists()


def test_collects_function_scope_fixtures():
    code = """
    @pytest.fixture()
    def myfixture(): ...

    @given(st.none())
    def test_with_fixture(myfixture, v): ...
    """

    assert collect_names(code) == {"test_with_fixture"}


def test_collects_test_with_just_generate_phase():
    code = """
    @settings(phases=[Phase.generate])
    @given(st.none())
    def test_a(n):
        pass
    """
    assert collect_names(code) == {"test_a"}


def test_skips_test_with_no_generate_phase():
    code = """
    @settings(phases=set(Phase) - {Phase.generate})
    @given(st.none())
    def test_a(n):
        pass
    """
    assert not collect_names(code)


def test_skips_derandomize():
    code = """
    @given(st.integers())
    @settings(derandomize=True)
    def test_a(n):
        pass
    """
    assert not collect_names(code)


def test_skips_suppressed_nested_given():
    code = """
    @given(st.integers())
    @settings(suppress_health_check=[HealthCheck.nested_given])
    def test_a(n):
        pass
    """
    assert not collect_names(code)


def test_collects_blanket_suppressed_health_checks():
    code = """
    @given(st.integers())
    @settings(suppress_health_check=list(HealthCheck))
    def test_a(n):
        pass
    """
    assert collect_names(code) == {"test_a"}


def test_notes_items_which_are_not_functions():
    collector = _ItemsCollector()
    database = BackgroundWriteDatabase(InMemoryExampleDatabase())
    session = SimpleNamespace(
        config=SimpleNamespace(),
        items=[SimpleNamespace(nodeid="README.rst::doctest")],
    )
    with local_settings(settings(database=database)):
        collector.pytest_collection_finish(session)
    assert collector.not_collected == {
        "README.rst::doctest": {"status_reason": "not_a_function"}
    }


def test_notes_tests_it_cannot_set_up(capsys):
    code = """
    @pytest.mark.hypothesis
    def test_a():
        pass
    """
    result = collect(code)
    assert not result.fuzz_targets
    (reason,) = result.not_collected.values()
    assert reason["status_reason"] == "error"
    assert "AttributeError" in reason["traceback"]
    assert "no Hypothesis tests found" in capsys.readouterr().out


def test_debug_shows_what_pytest_collected(capsys):
    code = """
    @given(st.integers())
    def test_a(n):
        pass
    """
    assert len(collect(code, debug=True).fuzz_targets) == 1
    out = capsys.readouterr().out
    assert out.startswith("debug:")
    assert "test_a" in out


def test_exits_if_pytest_collects_nothing(tmp_path, capsys):
    with pytest.raises(SystemExit) as err:
        collect_tests([str(tmp_path)])
    assert err.value.code == pytest.ExitCode.NO_TESTS_COLLECTED
    assert "pytest didn't collect any tests" in capsys.readouterr().out


def test_exits_if_pytest_fails(tmp_path, capsys):
    with pytest.raises(SystemExit) as err:
        collect_tests([str(tmp_path / "missing.py")])
    assert err.value.code == pytest.ExitCode.USAGE_ERROR
    assert "pytest returned exit code 4" in capsys.readouterr().out


def test_exits_without_a_database(tmp_path):
    path = write_test_for_this_process(tmp_path)
    with (
        local_settings(settings(database=None)),
        pytest.raises(SystemExit) as err,
    ):
        collect_tests([str(path)])
    assert err.value.code == NO_DATABASE_MESSAGE


def test_database_keys_match_pytest_plugin(tmp_path):
    # otherwise pytest wouldn't replay the failures that we save.
    code = """
    import json
    import os
    import unittest
    from pathlib import Path

    import pytest
    from hypothesis import HealthCheck, given, settings, strategies as st
    from hypothesis.database import InMemoryExampleDatabase
    from hypothesis.internal.escalation import current_pytest_item
    from hypothesis.stateful import RuleBasedStateMachine, get_state_machine_test, rule

    class RecordingDatabase(InMemoryExampleDatabase):
        def fetch(self, key):
            if len(key) == 48:  # i.e. not the key plus a suffix
                item = [current_pytest_item.value.nodeid, key.hex()]
                with Path(__file__).with_name("keys.jsonl").open("a") as f:
                    f.write(json.dumps(item) + "\\n")
            yield from super().fetch(key)

    if "RECORD_KEYS" in os.environ:
        settings.register_profile("record", database=RecordingDatabase())
        settings.load_profile("record")

    @pytest.fixture(params=[1, 2], scope="module")
    def param(request):
        return request.param

    @given(st.none())
    def test_plain(x): ...

    @pytest.mark.parametrize("n", [1, 2])
    @given(x=st.none())
    def test_mark(n, x): ...

    @given(st.none())
    def test_fixture(param, x): ...

    @settings(suppress_health_check=list(HealthCheck))
    @given(st.none())
    def test_fixture_suppressed(param, x): ...

    class Base:
        @given(st.none())
        def test_inherited(self, x): ...

    class TestParametrized(Base):
        @pytest.fixture(autouse=True)
        def use_param(self, param): ...

    class TestInherited(Base): ...

    class TestAlsoInherited(Base): ...

    class TestDefinesAndInherits(TestInherited):
        @given(st.none())
        def test_defined(self, x): ...

    class TestUnittest(unittest.TestCase):
        @given(st.none())
        def test_method(self, x): ...

    class Machine(RuleBasedStateMachine):
        @rule()
        def step(self): ...

    test_machine = get_state_machine_test(Machine)
    """
    path = write_test_for_this_process(tmp_path, inspect.cleandoc(code))
    fuzz_keys = {
        target.nodeid: target.database_key.hex()
        for target in collect_tests([str(path)]).fuzz_targets
    }
    subprocess.run(
        [sys.executable, "-m", "pytest", str(path)],
        env={**os.environ, "RECORD_KEYS": "1"},
        check=True,
    )
    lines = (tmp_path / "keys.jsonl").read_text("utf-8").splitlines()
    assert fuzz_keys == dict(map(json.loads, lines))
    assert len(fuzz_keys) == len(set(fuzz_keys.values())) == 15
