# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import ast
import hashlib
import inspect
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from types import ModuleType

import pytest

from hypothesis import example, given, note, settings, strategies as st
from hypothesis.configuration import set_hypothesis_home_dir, storage_directory
from hypothesis.internal.compat import PYPY
from hypothesis.internal.constants_ast import (
    Constants,
    ConstantVisitor,
    TooManyConstants,
    _constants_file_str,
    _constants_from_source,
    constants_from_module,
    is_local_module_file,
)
from hypothesis.internal.scrutineer import ModuleLocation

from tests.common.utils import skipif_emscripten, skipif_threading

constant_ints = st.integers(max_value=-101) | st.integers(min_value=101)
constant_floats = st.floats(allow_nan=False, allow_infinity=False).filter(
    lambda x: x != 0
)
constant_bytes = st.binary(min_size=1, max_size=50)
constant_strings = st.text(min_size=1, max_size=10).filter(lambda s: not s.isspace())
constants = constant_ints | constant_floats | constant_bytes | constant_strings

constants_classes = st.builds(
    Constants,
    integers=st.sets(constant_ints),
    floats=st.sets(constant_floats),
    bytes=st.sets(constant_bytes),
    strings=st.sets(constant_strings),
    patterns=st.sets(
        st.sampled_from(
            [r"\d+", r"['\"]\\", "\n|\u2028é", rb"\w*", b"[\x00-\xff]", "a" * 50 + "?"]
        )
    ),
)


def constants_from_ast(tree):
    visitor = ConstantVisitor(limit=True)
    visitor.visit(tree)
    return visitor.constants


def test_constants_set_from_type_invalid():
    with pytest.raises(ValueError):
        Constants().set_for_type("not_a_type")


@given(st.integers())
def test_constants_contains(n):
    assert n in Constants(integers={n})


@given(constants_classes)
def test_constants_not_equal_to_set(constants):
    assert constants != set()
    assert constants != set(constants)


@pytest.mark.parametrize(
    "source, expected",
    [
        (
            """
            a1 = 142
            a2 = 3.14
            a3 = 'test1'
            a4 = b'test2'
            a5 = (101, 102)
            a6 = frozenset([103])
            """,
            {142, 3.14, 101, 102, 103, "test1", b"test2"},
        ),
        (
            "a = (101, (102, 103), frozenset([104, 105]))",
            {101, 102, 103, 104, 105},
        ),
        ("a = {'b': 101}", {"b", 101}),
        ("a = [101]", {101}),
        ("a = +142", {142}),
        ("a = 101 + 102", {101, 102}),
        ("a = ~ 142", {142}),
        ("a = 3.5j", {3.5}),
        ("a = -3.5j", {-3.5}),
        ("a = 101 + 3.5j", {101, 3.5}),
        # the following cases are ignored:
        # * booleans
        # * None
        # * Ellipsis
        # * math.inf and math.nan (not constants, but we don't want to collect them
        #   even if they were)
        # * ±0.0
        # * f-strings
        # * long strings
        # * pure-whitespace strings
        # * standalone string expressions (strings not assigned to a variable).
        #   This covers docstrings of all kinds.
        # * small integers
        # * the empty bytestring b""
        ("a = True", set()),
        ("a = False", set()),
        ("a = not False", set()),
        ("a = 1e999", set()),
        ("a = math.inf", set()),
        ("a = math.nan", set()),
        ('a = f"test {x}"', set()),
        (f'a = "{"b" * 100}"', set()),
        ('a = ""', set()),
        ('a = " "', set()),
        ('a = "\\n    \\n  \\n"', set()),
        ("'test'", set()),
        ("'test with \\n newlines'", set()),
        ("a = 10", set()),
        ("a = -1", set()),
        ("a = b''", set()),
        ("a = None", set()),
        ("a = ...", set()),
        # 1e999j overflows to inf
        ("a = 1e999j", set()),
        ("a = 0.0", set()),
        ("a = -0.0", set()),
    ],
)
def test_constants_from_ast(source, expected):
    source = textwrap.dedent(source)
    tree = ast.parse(source)
    assert set(constants_from_ast(tree)) == expected


@given(st.integers(max_value=-101))
def test_parses_negatives(n):
    assert constants_from_ast(ast.parse(f"a = {n}")) == Constants(integers={n})


@given(st.tuples(constants))
def test_tuple_constants(value):
    tree = ast.parse(str(value))
    assert set(constants_from_ast(tree)) == set(value)


@given(st.frozensets(constants))
def test_frozenset_constants(value):
    tree = ast.parse(str(value))
    assert set(constants_from_ast(tree)) == set(value)


@skipif_threading
@skipif_emscripten
@pytest.mark.xfail(
    condition=settings.get_current_profile_name() != "ci",
    strict=False,
    reason="Requires clean environment",
)
def test_constants_from_running_file(tmp_path):
    p = tmp_path / "my_constants.py"
    p.write_text(
        textwrap.dedent(
            """
        import sys
        # stdlib
        import json
        # third-party
        import pytest
        import hypothesis
        from hypothesis.internal.constants_ast import (
            is_local_module_file,
            constants_from_module,
            Constants
        )

        # these modules are in fact detected as local if they are installed
        # as editable (as is common for contributors). Prevent the ast constant
        # logic from picking up on them
        for module in sys.modules.copy():
            if module.startswith("hypofuzz"):
                del sys.modules[module]

        constants = Constants()
        for module in sys.modules.values():
            if getattr(module, "__file__", None) is not None and is_local_module_file(
                module.__file__
            ):
                constants |= constants_from_module(module)

        expected = Constants(
            strings={'float', 'string', 'bytes', 'integer', 'test', 'hypofuzz', '__file__'},
            floats={3.14},
            bytes={b'test'},
            integers={142, 101, 102, 103, 104},
        )
        assert constants == expected, set(constants).symmetric_difference(set(expected))

        # local
        a = 142
        b = "test"
        c = True
        d = 3.14
        e = b"test"
        f = (101, 102)
        g = frozenset([103, 104])
        """,
        ),
        encoding="utf-8",
    )
    # this test doubles as a regression test for
    # https://github.com/HypothesisWorks/hypothesis/issues/4375. Fail on comparisons
    # between bytes and str.
    subprocess.check_call([sys.executable, "-bb", str(p)])


def test_constants_from_bad_module():
    # covering test for the except branch
    module = ModuleType("nonexistent")
    assert constants_from_module(module) == Constants()


@pytest.mark.parametrize(
    "path",
    [
        "/path/to/tests/module",
        "/path/to/test/module",
        "/a/test_file.py",
        "/a/file_test.py",
    ],
)
def test_local_modules_ignores_test_modules(path, monkeypatch):
    # test files are rejected by their path alone, before the expensive lookup
    def from_path(path):
        raise AssertionError("resolved a test file's path")

    monkeypatch.setattr(ModuleLocation, "from_path", from_path)
    assert not is_local_module_file.__wrapped__(path)


@pytest.mark.parametrize(
    "path",
    [
        "/path/to/site-packages/module.py",
        "C:\\path\\to\\site-packages\\module.py",
    ],
)
def test_local_modules_ignores_site_packages(path, monkeypatch):
    # installed packages are rejected by their path alone, with either separator
    def from_path(path):
        raise AssertionError("resolved a site-packages path")

    monkeypatch.setattr(ModuleLocation, "from_path", from_path)
    assert not is_local_module_file.__wrapped__(path)


@skipif_threading
@pytest.mark.skipif(PYPY, reason="no memory error on pypy")
def test_ignores_ast_parse_error(tmp_path):
    p = tmp_path / "errors_on_parse.py"
    p.write_text("[1, " * 200 + "]" * 200, encoding="utf-8")
    module = ModuleType("<test_ignores_ast_parse_error>")
    module.__file__ = str(p)

    source = inspect.getsource(module)
    with pytest.raises(MemoryError):
        ast.parse(source)

    assert constants_from_module(module) == Constants()


@example(
    constants=Constants(
        integers={-101, 101},
        floats={101.0},
        bytes=set(),
        strings=set(),
    ),
)
@example(
    constants=Constants(
        integers={-101, 100},
        floats={-101.0, 101.0},
        bytes={b"-101.0", b"101.0"},
        strings={"-101.0", "101.0"},
    ),
)
@given(constants_classes)
def test_constant_visitor_roundtrips_string(constants):
    # our files in storage_directory("constants") rely on this roundtrip
    roundtripped = _constants_from_source(_constants_file_str(constants), limit=True)
    # short patterns are also collected as strings or bytes
    for p in constants.patterns:
        if len(p) <= 20:
            constants.add(p)

    note(f"{constants=}")
    note(f"{roundtripped=}")
    assert roundtripped == constants


@pytest.mark.parametrize(
    "source, expected",
    [
        (r"a = r'\d+'", {r"\d+"}),
        (r"a = R'\d+'", {r"\d+"}),
        (r"a = rb'\d+'", {rb"\d+"}),
        (r"a = Br'\d+'", {rb"\d+"}),
        (r'a = r"""\d+"""', {r"\d+"}),
        (r"a = f(r'\d+', r'\w')", {r"\d+", r"\w"}),
        # column offsets are in utf-8 bytes
        (r"a = 'é😍', r'\d+'", {r"\d+"}),
        ("a = [\r\n    r'x+',\r\n]", {"x+"}),
        # the first of several concatenated literals determines the prefix
        (r"a = r'\d' '+'", {r"\d+"}),
        (r"a = '\\d' r'+'", set()),
        # the following are ignored:
        # * non-raw strings
        ("a = 'x+'", set()),
        ("a = b'x+'", set()),
        ("a = u'x+'", set()),
        # * patterns which can only match themselves
        ("a = r'abc'", set()),
        # * invalid patterns, or those which emit a warning
        ("a = r'(x+'", set()),
        ("a = r'[[a]'", set()),
        # * long patterns
        (f"a = r'{'x' * 100}+'", set()),
        # * docstrings and f-strings
        ("r'x+'", set()),
        ("a = rf'x+{y}'", set()),
    ],
)
def test_collects_patterns_from_raw_strings(source, expected):
    assert _constants_from_source(source, limit=True).patterns == expected
    assert _constants_from_source(source.encode(), limit=True).patterns == expected


def test_collects_patterns_with_declared_encoding():
    source = "# coding: latin-1\na = 'é', r'é+'".encode("latin-1")
    assert _constants_from_source(source, limit=True).patterns == {"é+"}


def test_patterns_count_towards_limit():
    # too long to be collected as strings
    patterns = [f"r'{i:030}+'" for i in range(ConstantVisitor.CONSTANTS_LIMIT + 1)]
    source = f"a = [{', '.join(patterns)}]"
    assert _constants_from_source(source, limit=True) == Constants()
    assert len(_constants_from_source(source, limit=False).patterns) == len(patterns)


def test_too_many_constants():
    visitor = ConstantVisitor(limit=True)
    # start at n=1000 to avoid ConstantVisitor ignoring small integers
    s = "; ".join(
        f"n = {i}" for i in range(1000, 1000 + ConstantVisitor.CONSTANTS_LIMIT + 1)
    )
    # visitor should raise on too many constants
    with pytest.raises(TooManyConstants):
        visitor.visit(ast.parse(s))

    # and also _constants_from_source should return empty on too many constants
    assert _constants_from_source(s, limit=True) == Constants()

    # but it parses fine with limit=False
    visitor = ConstantVisitor(limit=False)
    visitor.visit(ast.parse(s))
    assert _constants_from_source(s, limit=False) == Constants(
        integers=set(range(1000, 1000 + ConstantVisitor.CONSTANTS_LIMIT + 1))
    )


@skipif_threading  # concurrent writes to the same file
def test_module_too_large(tmp_path):
    constant = 11231783

    p = tmp_path / "large_file.py"
    content = f"a = {constant}\n\n" + "#" * (512 * 1024 + 1)
    p.write_text(content, encoding="utf-8")

    module = ModuleType("large_module")
    module.__file__ = str(p)
    assert constants_from_module(module) == Constants()
    assert constants_from_module(module, limit=False) == Constants(integers={constant})


@skipif_threading  # concurrent writes to the same file
def test_cache_file_is_written_via_a_temporary_file(tmp_path, monkeypatch):
    constant = 18710297
    p = tmp_path / "cached_constants.py"
    p.write_text(f"a = {constant}\n", encoding="utf-8")
    module = ModuleType("cached_constants")
    module.__file__ = str(p)

    temp_paths = []
    real_mkstemp = tempfile.mkstemp

    def recording_mkstemp(*args, **kwargs):
        fd, path = real_mkstemp(*args, **kwargs)
        temp_paths.append(path)
        return fd, path

    monkeypatch.setattr(tempfile, "mkstemp", recording_mkstemp)
    # use an empty storage directory, so the cache file can't already exist
    previous_home_dir = storage_directory().path
    set_hypothesis_home_dir(tmp_path / "hypothesis_home")
    try:
        assert constants_from_module(module) == Constants(integers={constant})
        source_hash = hashlib.sha1(p.read_bytes()).hexdigest()[:16]
        cache_p = storage_directory("constants").path / f"{source_hash}_v2"
        cached = _constants_from_source(cache_p.read_bytes(), limit=True)
    finally:
        set_hypothesis_home_dir(previous_home_dir)

    assert cached == Constants(integers={constant})
    assert len(temp_paths) == 1
    assert not Path(temp_paths[0]).exists()
