# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import importlib
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from hypothesis import given, strategies as st
from hypothesis.extra._patching import (
    FAIL_MSG,
    HEADER,
    get_patch_for,
    indent,
    make_patch,
)
from hypothesis.internal.compat import WINDOWS
from hypothesis.stateful import RuleBasedStateMachine, get_state_machine_test, rule

from .callables import WHERE, BlankLines, Cases, covered, fn, undef_name
from .toplevel import WHERE_TOP, fn_top
from tests.common.utils import skipif_threading

SIMPLE = (
    fn,
    ("fn(\n    x=1,\n)", FAIL_MSG),
    indent('@example(x=1).via("discovered failure")', prefix="+"),
)
CASES = (
    Cases.mth,
    ('mth(\n    n=100,\n    label="a long label which forces a newline",\n)', FAIL_MSG),
    indent(
        '@example(n=100, label="a long label which forces a newline")'
        '.via(\n    "discovered failure"\n)',
        prefix="+    ",
    ),
)
TOPLEVEL = (
    fn_top,
    ("fn_top(\n    x=1,\n)", FAIL_MSG),
    indent('@hypothesis.example(x=1).via("discovered failure")', prefix="+"),
)
COVERING = (
    covered,
    ("covered(\n    x=0,\n)", "covering example"),
    indent('@example(x=1).via("covering example")', prefix="-")
    + "\n"
    + indent('@example(x=0).via("covering example")', prefix="+"),
)
UNDEF_NAME = (
    undef_name,
    ("undef_name(\n    array=array([100], dtype=int8),\n)", FAIL_MSG),
    '+@example(array=np.array([100], dtype=np.int8)).via("discovered failure")',
)


def strip_trailing_whitespace(s):
    """Patches have whitespace-only lines; strip that out."""
    return re.sub(r" +$", "", s, flags=re.MULTILINE)


@pytest.mark.parametrize(
    "tst, example, expected",
    [
        pytest.param(*SIMPLE, id="simple"),
        pytest.param(*CASES, id="cases"),
    ],
)
def test_adds_simple_patch(tst, example, expected):
    where, before, after = get_patch_for(tst, [example])
    assert Path(where) == WHERE
    added = set(after.splitlines()) - set(before.splitlines())
    assert added == {line.lstrip("+") for line in expected.splitlines()}


def test_does_not_indent_blank_lines():
    _, before, after = get_patch_for(BlankLines.mth, [("mth(\n    n=1,\n)", FAIL_MSG)])
    assert "\n\n" in before
    added = '    @example(n=1).via("discovered failure")\n'
    assert after.replace(added, "") == before


SIMPLE_PATCH_BODY = f'''\
--- ./{WHERE}
+++ ./{WHERE}
@@ -21,6 +21,7 @@


 @given(st.integers())
{{0}}
 def fn(x):
     """A trivial test function."""

'''
CASES_PATCH_BODY = f'''\
--- ./{WHERE}
+++ ./{WHERE}
@@ -28,6 +28,9 @@
 class Cases:
     @example(n=0, label="whatever")
     @given(st.integers(), st.text())
{{0}}
     def mth(self, n, label):
         """Indented method with existing example decorator."""

'''
TOPLEVEL_PATCH_BODY = f'''\
--- ./{WHERE_TOP}
+++ ./{WHERE_TOP}
@@ -19,5 +19,6 @@


 @hypothesis.given(st.integers())
{{0}}
 def fn_top(x):
     """A trivial test function."""
'''
COVERING_PATCH_BODY = f'''\
--- ./{WHERE}
+++ ./{WHERE}
@@ -34,7 +34,7 @@

 @given(st.integers())
 @example(x=2).via("not a literal when repeated " * 2)
{{0}}
 def covered(x):
     """A test function with a removable explicit example."""

'''

UNDEF_NAME_PATCH_BODY = f"""\
--- ./{WHERE}
+++ ./{WHERE}
@@ -40,6 +40,7 @@


 @given(npst.arrays(np.int8, 1))
{{0}}
 def undef_name(array):
     assert sum(array) < 100

"""


@pytest.mark.parametrize(
    "tst, example, expected, body, remove",
    [
        pytest.param(*SIMPLE, SIMPLE_PATCH_BODY, (), id="simple"),
        pytest.param(*CASES, CASES_PATCH_BODY, (), id="cases"),
        pytest.param(*TOPLEVEL, TOPLEVEL_PATCH_BODY, (), id="toplevel"),
        pytest.param(
            *COVERING, COVERING_PATCH_BODY, ("covering example",), id="covering"
        ),
        pytest.param(*UNDEF_NAME, UNDEF_NAME_PATCH_BODY, (), id="undef_name"),
    ],
)
def test_make_full_patch(tst, example, expected, body, remove):
    when = datetime.now()
    msg = "a message from the test"
    author = "the patch author"
    expected = HEADER.format(when=when, msg=msg, author=author) + body.format(expected)

    triple = get_patch_for(tst, [example], strip_via=remove)
    got = make_patch([triple], when=when, msg=msg, author=author)
    stripped = strip_trailing_whitespace(got)

    assert stripped.splitlines() == expected.splitlines()


@pytest.mark.parametrize("n", [0, 1, 2])
def test_invalid_syntax_cases_dropped(n):
    tst, (ex, via), _expected = SIMPLE
    example_ls = [(ex.replace("x=1", f"x={x}"), via) for x in range(n)]
    example_ls.insert(-1, ("fn(\n    x=<__main__.Cls object at 0x>,\n)", FAIL_MSG))

    got = get_patch_for(tst, example_ls)
    if n == 0:
        assert got is None, "no valid examples, and hence no patch"
        return
    where, _, after = got

    assert Path(where) == WHERE
    assert after.count("@example(x=") == n


def test_no_example_for_data_strategy():
    assert get_patch_for(fn, [("fn(x=data(...))", "msg")]) is None
    assert get_patch_for(fn, [("fn(123, data(...))", "msg")]) is None

    assert get_patch_for(fn, [("fn(x='data(...)')", "msg")]) is not None
    assert get_patch_for(fn, [("fn(Foo(data=data(...)))", "msg")]) is not None


def test_patch_order_preserved():
    _fname, _before, after = get_patch_for(fn, [("fn(x=1)", "msg"), ("fn(x=2)", "msg")])
    assert after.startswith(
        '@given(st.integers())\n@example(x=1).via("msg")\n@example(x=2).via("msg")'
    )

    _fname, _before, after = get_patch_for(fn, [("fn(x=2)", "msg"), ("fn(x=1)", "msg")])
    assert after.startswith(
        '@given(st.integers())\n@example(x=2).via("msg")\n@example(x=1).via("msg")'
    )


def test_deduplicates_examples():
    tst, example, expected = SIMPLE
    where, _, after = get_patch_for(tst, [example, example])
    assert Path(where) == WHERE
    assert after.count(expected.lstrip("+")) == 1


def test_only_includes_arguments_from_given():
    # including if we can't parse the others, and then without any duplicates
    examples = [
        "fn(\n    self=<Test(\n        x=1)>,\n    x=[2],\n)",
        "fn(\n    x=[2],\n    p=<object object at 0x7f>,  # comment\n)",
    ]
    _fname, before, after = get_patch_for(fn, [(ex, "msg") for ex in examples])
    assert set(after.splitlines()) - set(before.splitlines()) == {
        '@example(x=[2]).via("msg")'
    }
    assert after.count("@example(x=[2])") == 1


IDENTICAL_METHODS = """\
from hypothesis import example, given, strategies as st

class TestA:
    @given(st.integers())
    def test(self, n):
        pass

class TestB:
    @given(st.integers())
    def test(self, n):
        pass
"""


def test_patches_the_right_one_of_identical_methods(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "identical_methods.py"
    path.write_text(IDENTICAL_METHODS, encoding="utf-8")
    monkeypatch.syspath_prepend(tmp_path)
    module = importlib.import_module("identical_methods")
    monkeypatch.setitem(sys.modules, "identical_methods", module)

    triples = [
        get_patch_for(cls.test, [(f"test(\n    self=<x>,\n    n={n},\n)", FAIL_MSG)])
        for n, cls in enumerate([module.TestA, module.TestB])
    ]
    for chosen in ([1], [0, 1], [1, 0]):
        patch = make_patch([triples[i] for i in chosen])
        subprocess.run(["git", "apply"], input=patch.encode(), check=True)
        a, b = path.read_text(encoding="utf-8").split("class TestB:")
        assert ("@example(n=0)" in a) == (0 in chosen)
        assert "@example(n=1)" in b
        assert "@example(n=1)" not in a
        path.write_text(IDENTICAL_METHODS, encoding="utf-8")


def test_irretrievable_callable():
    # Check that we return None instead of raising an exception
    old_module = fn.__module__
    try:
        fn.__module__ = "this.does.not.exist"
        triple = get_patch_for(fn, [(SIMPLE[1], FAIL_MSG)])
    finally:
        fn.__module__ = old_module
    assert triple is None


def test_no_patch_for_stateful_tests():
    class Machine(RuleBasedStateMachine):
        @rule()
        def step(self):
            pass

    test = get_state_machine_test(Machine)
    example = "state = Machine()\nstate.step()\nstate.teardown()"
    assert get_patch_for(test, [(example, FAIL_MSG)]) is None


def test_no_patch_if_source_is_missing():
    namespace = {"given": given, "st": st, "__name__": __name__}
    exec("@given(st.integers())\ndef not_in_a_file(x): pass", namespace)
    example = ("not_in_a_file(x=1)", FAIL_MSG)
    assert get_patch_for(namespace["not_in_a_file"], [example]) is None


def test_does_not_repeat_existing_examples():
    example = ("covered(x=1)", "covering example")
    _fname, before, after = get_patch_for(covered, [example])
    assert before == after


@pytest.mark.parametrize(
    "before, after",
    [
        ("from hypothesis import given\n", "from hypothesis import example, given\n"),
        (
            "from hypothesis import (\n    given,\n)\n",
            "from hypothesis import (\n    example, given,\n)\n",
        ),
        ("from hypothesis import example, given\n", None),
        ("from hypothesis import *\n", None),
    ],
)
def test_make_patch_imports_example(tmp_path, monkeypatch, before, after):
    monkeypatch.chdir(tmp_path)
    path = Path("example.py")
    code = "@given()\ndef f(): pass\n"
    path.write_text(before + code, encoding="utf-8")
    new = f"@example()\n{code}"
    patch = make_patch([("example.py", code, new)])
    subprocess.run(["git", "apply"], input=patch.encode(), check=True)
    assert path.read_text(encoding="utf-8") == (after or before) + new


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_make_patch_keeps_unusual_newlines(tmp_path, monkeypatch, newline):
    monkeypatch.chdir(tmp_path)
    path = Path("example.py")
    code = "a = 1\n\f\nb = '\u2028'\nc = 2\n".replace("\n", newline)
    path.write_bytes(code.encode())
    patch = make_patch([("example.py", "c = 2\n", "x = 0\nc = 3\n")])
    subprocess.run(["git", "apply"], input=patch.encode(), check=True)
    expected = code.replace("c = 2", f"x = 0{newline}c = 3")
    assert path.read_bytes().decode() == expected


TESTSCRIPT_DUMPS_PATCH = """
from hypothesis import Phase, given, settings, strategies as st

@settings(phases=list(Phase))
@given(st.integers(0, 10), st.integers(0, 10))
def test_failing_pbt(x, y):
    assert not x
"""
ADDED_LINES = """
+@example(
+    x=1,
+    y=0,  # or any other generated value
+).via("discovered failure")
"""


def test_make_patch_handles_missing_trailing_newline(tmp_path):
    # see https://github.com/HypothesisWorks/hypothesis/issues/4744
    p = tmp_path / "example.py"
    p.write_text("a = 1\nb = 2", encoding="utf-8")  # note: no trailing newline
    when = datetime.now()
    msg = "a message from the test"
    author = "the patch author"
    got = make_patch([(str(p), "a = 1", "a = 11")], when=when, msg=msg, author=author)
    expected = HEADER.format(when=when, msg=msg, author=author) + (
        f"--- ./{p}\n"
        f"+++ ./{p}\n"
        "@@ -1,2 +1,2 @@\n"
        "-a = 1\n"
        "+a = 11\n"
        " b = 2\n"
        "\\ No newline at end of file\n"
    )
    assert got == expected


def test_make_patch_handles_missing_trailing_newline_on_changed_line(tmp_path):
    # both sides lack a trailing newline and the differing last line forces
    # two markers, with the `-` marker in the middle of the diff.
    p = tmp_path / "example.py"
    p.write_text("x = 1\nlast = old", encoding="utf-8")
    when = datetime.now()
    msg = "a message from the test"
    author = "the patch author"
    got = make_patch(
        [(str(p), "last = old", "last = new")], when=when, msg=msg, author=author
    )
    expected = HEADER.format(when=when, msg=msg, author=author) + (
        f"--- ./{p}\n"
        f"+++ ./{p}\n"
        "@@ -1,2 +1,2 @@\n"
        " x = 1\n"
        "-last = old\n"
        "\\ No newline at end of file\n"
        "+last = new\n"
        "\\ No newline at end of file\n"
    )
    assert got == expected


@skipif_threading
@pytest.mark.skipif(WINDOWS, reason="backslash support is tricky")
def test_pytest_reports_patch_file_location(pytester):
    script = pytester.makepyfile(TESTSCRIPT_DUMPS_PATCH)
    result = pytester.runpytest(script)
    result.assert_outcomes(failed=1)

    fname_pat = r"\.hypothesis/patches/\d{4}-\d\d-\d\d--[0-9a-f]{8}.patch"
    pattern = f"`git apply ({fname_pat})` to add failing test cases to your code\\."
    print(f"{pattern=}")
    print(f"result.stdout=\n{indent(str(result.stdout), '    ')}")
    fname = re.search(pattern, str(result.stdout)).group(1)
    patch = Path(pytester.path).joinpath(fname).read_text(encoding="utf-8")
    print(patch)
    assert ADDED_LINES in patch
