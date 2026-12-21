# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import sys
from pathlib import Path

import pytest

from hypothesis.internal import scrutineer
from hypothesis.internal.compat import PYPY, WINDOWS
from hypothesis.internal.scrutineer import (
    ModuleLocation,
    make_report,
)

from tests.common.utils import skipif_threading

# We skip tracing for explanations under PyPy, where it has a large performance
# impact, or if there is already a trace function (e.g. coverage or a debugger)
pytestmark = pytest.mark.skipif(PYPY or sys.gettrace(), reason="See comment")

BUG_MARKER = "# BUG"
DEADLINE_PRELUDE = """
from datetime import timedelta
from hypothesis.errors import DeadlineExceeded
"""
PRELUDE = """
from hypothesis import Phase, given, settings, strategies as st

@settings(phases=tuple(Phase), derandomize=True)
"""
TRIVIAL = """
@given(st.integers())
def test_reports_branch_in_test(x):
    if x > 10:
        raise AssertionError  # BUG
"""
MULTIPLE_BUGS = """
@given(st.integers(), st.integers())
def test_reports_branch_in_test(x, y):
    if x > 10:
        raise (AssertionError if x % 2 else Exception)  # BUG
"""
FRAGMENTS = (
    pytest.param(TRIVIAL, id="trivial"),
    pytest.param(MULTIPLE_BUGS, id="multiple-bugs"),
)


def get_reports(file_contents, *, testdir):
    # Takes the source code string with "# BUG" comments, and returns a list of
    # multi-line report strings which we expect to see in explain-mode output.
    # The list length is the number of explainable bugs, usually one.
    test_file = str(testdir.makepyfile(file_contents))
    pytest_stdout = str(testdir.runpytest_inprocess(test_file, "--tb=native").stdout)

    # mypyc-compiled black/blib2to3 caches module references at the C level,
    # which can desync from sys.modules after pytester's
    # SysModulesSnapshot.restore() evicts blib2to3.pygram. The next
    # `from . import pygram` then raises KeyError (newer mypyc) or
    # AttributeError (older mypyc).
    upstream_crashes = (
        "AttributeError: module 'blib2to3.pygram' has no attribute 'python_symbols'",
        "KeyError: 'blib2to3.pygram'",
    )
    if any(c in pytest_stdout for c in upstream_crashes):
        pytest.xfail(reason="upstream error in Black/mypyc")

    reports = [
        make_report([(test_file, i)])
        for i, line in enumerate(file_contents.splitlines())
        if line.endswith(BUG_MARKER)
    ]
    expected = [
        ("\n".join(r), "\n    | ".join(r)) for r in reports  # single, ExceptionGroup
    ]
    return pytest_stdout, expected


@skipif_threading  # runpytest_inprocess is not thread safe
@pytest.mark.parametrize("code", FRAGMENTS)
def test_explanations(code, testdir):
    pytest_stdout, expected = get_reports(PRELUDE + code, testdir=testdir)
    assert len(expected) == code.count(BUG_MARKER)
    for single, group in expected:
        assert single in pytest_stdout or group in pytest_stdout


@skipif_threading  # runpytest_inprocess is not thread safe
@pytest.mark.parametrize("code", FRAGMENTS)
def test_no_explanations_if_deadline_exceeded(code, testdir):
    code = code.replace("AssertionError", "DeadlineExceeded(timedelta(), timedelta())")
    pytest_stdout, _ = get_reports(DEADLINE_PRELUDE + PRELUDE + code, testdir=testdir)
    assert "Explanation:" not in pytest_stdout


NO_SHOW_CONTEXTLIB = """
from contextlib import contextmanager
from hypothesis import given, strategies as st, Phase, settings

@contextmanager
def ctx():
    yield

@settings(phases=list(Phase))
@given(st.integers())
def test(x):
    with ctx():
        assert x < 100
"""


@skipif_threading  # runpytest_inprocess is not thread safe
@pytest.mark.skipif(PYPY, reason="Tracing is slow under PyPy")
def test_skips_uninformative_locations(testdir):
    pytest_stdout, _ = get_reports(NO_SHOW_CONTEXTLIB, testdir=testdir)
    assert "Explanation:" not in pytest_stdout


def test_zipimported_stdlib_counts_as_stdlib(monkeypatch):
    # Under Pyodide the stdlib is imported from e.g. "/lib/python314.zip".
    monkeypatch.setattr(sys, "path", [*sys.path, "/fake/python314.zip"])
    assert Path("/fake/python314.zip") in scrutineer._stdlib_dirs()


@pytest.mark.skipif(WINDOWS, reason="creating symlinks needs extra privileges")
def test_symlinked_stdlib_and_site_packages(tmp_path, monkeypatch):
    # A nixpkgs python3.withPackages environment has real stdlib and
    # site-packages directories whose entries are symlinks into the nix store.
    env = tmp_path / "env"
    stdlib_module = env / "json" / "__init__.py"
    site_packages_module = env / "site-packages" / "pkg" / "__init__.py"
    for module in [stdlib_module, site_packages_module]:
        target = tmp_path / "store" / module.parent.name
        target.mkdir(parents=True)
        (target / "__init__.py").touch()
        module.parent.parent.mkdir(parents=True, exist_ok=True)
        module.parent.symlink_to(target, target_is_directory=True)

    monkeypatch.setattr(scrutineer, "STDLIB_DIRS", {env})
    monkeypatch.setattr(scrutineer, "SITE_PACKAGES_DIRS", {env / "site-packages"})
    assert ModuleLocation.from_path(str(stdlib_module)) is ModuleLocation.STDLIB
    assert (
        ModuleLocation.from_path(str(site_packages_module))
        is ModuleLocation.SITE_PACKAGES
    )
