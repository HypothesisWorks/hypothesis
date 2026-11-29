# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import signal

import pytest

from hypothesis.internal.compat import WINDOWS

from tests.common.utils import skipif_emscripten

pytest_plugins = "pytester"

pexpect = pytest.importorskip("pexpect")


def _close(child):
    try:
        child.close(force=True)
    except pexpect.ExceptionPexpect:
        # ptyprocess gives up if the child doesn't die quickly enough
        child.kill(signal.SIGKILL)


FAILING_TEST = """
from hypothesis import given, settings, strategies as st

@settings(database=None)
@given(st.integers())
def test_fails(x):
    y = x + 1  # first line of the body
    assert x < 10
"""

PASSING_TEST = """
from hypothesis import given, settings, strategies as st

@settings(database=None)
@given(st.integers())
def test_passes(x):
    y = x + 1  # first line of the body
"""

DECORATED_FAILING_TEST = """
import functools
from hypothesis import given, settings, strategies as st

def my_decorator(f):
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        print("MY DECORATOR RAN")
        return f(*args, **kwargs)
    return wrapper

@my_decorator
@settings(database=None)
@given(st.integers())
def test_fails(x):
    y = x + 1  # first line of the body
    assert x < 10
"""


@skipif_emscripten
@pytest.mark.skipif(WINDOWS, reason="pexpect.spawn not supported on Windows")
# pexpect forks, and 3.15 warns about forking from a process with threads in it,
# which we are under xdist.
@pytest.mark.filterwarnings("ignore:.*is multi-threaded.*:DeprecationWarning")
def test_trace_stops_in_test_body_with_minimal_example(pytester, request):
    pytester.makepyfile(FAILING_TEST)
    child = pytester.spawn_pytest("-p no:cacheprovider --trace", expect_timeout=30)
    request.addfinalizer(lambda: _close(child))
    # We stop at the first line of the test body, not in the @given wrapper:
    # first for the first generated example ...
    child.expect(r"\(Pdb\) ")
    assert "first line of the body" in child.before.decode(errors="replace")
    child.sendline("c")
    # ... and then for the minimal failing example.
    child.expect(r"\(Pdb\) ")
    assert "first line of the body" in child.before.decode(errors="replace")
    child.sendline("p x")
    # Newer versions of pdb colorize output, so match a whole word rather
    # than checking the last line verbatim.
    child.expect(r"\b10\b")
    child.expect(r"\(Pdb\) ")
    child.sendline("c")
    index = child.expect([r"\(Pdb\) ", pexpect.EOF])
    assert index == 1, "unexpected third pdb prompt"
    assert "1 failed" in child.before.decode(errors="replace")


@skipif_emscripten
@pytest.mark.skipif(WINDOWS, reason="pexpect.spawn not supported on Windows")
# pexpect forks, and 3.15 warns about forking from a process with threads in it,
# which we are under xdist.
@pytest.mark.filterwarnings("ignore:.*is multi-threaded.*:DeprecationWarning")
def test_trace_stops_once_in_passing_test(pytester, request):
    pytester.makepyfile(PASSING_TEST)
    child = pytester.spawn_pytest("-p no:cacheprovider --trace", expect_timeout=30)
    request.addfinalizer(lambda: _close(child))
    child.expect(r"\(Pdb\) ")
    assert "first line of the body" in child.before.decode(errors="replace")
    child.sendline("c")
    index = child.expect([r"\(Pdb\) ", pexpect.EOF])
    assert index == 1, "unexpected second pdb prompt"
    assert "1 passed" in child.before.decode(errors="replace")


@skipif_emscripten
@pytest.mark.skipif(WINDOWS, reason="pexpect.spawn not supported on Windows")
# pexpect forks, and 3.15 warns about forking from a process with threads in it,
# which we are under xdist.
@pytest.mark.filterwarnings("ignore:.*is multi-threaded.*:DeprecationWarning")
def test_trace_does_not_strip_other_decorators(pytester, request):
    # We only ever unwrap pytest's own --trace wrapper; a user's decorator
    # outside @given must still run.
    pytester.makepyfile(DECORATED_FAILING_TEST)
    child = pytester.spawn_pytest("-p no:cacheprovider -s --trace", expect_timeout=30)
    request.addfinalizer(lambda: _close(child))
    child.expect(r"\(Pdb\) ")
    out = child.before.decode(errors="replace")
    assert "MY DECORATOR RAN" in out
    assert "first line of the body" in out
    child.sendline("c")
    child.expect(r"\(Pdb\) ")
    child.sendline("c")
    child.expect(pexpect.EOF)
    assert "1 failed" in child.before.decode(errors="replace")


@skipif_emscripten
@pytest.mark.skipif(WINDOWS, reason="pexpect.spawn not supported on Windows")
# pexpect forks, and 3.15 warns about forking from a process with threads in it,
# which we are under xdist.
@pytest.mark.filterwarnings("ignore:.*is multi-threaded.*:DeprecationWarning")
def test_trace_falls_back_if_pytest_internals_change(pytester, request):
    # If pytest's private debugger API goes away, we should leave pytest's own
    # --trace behaviour alone rather than erroring.  pytest itself calls
    # `_init_pdb` when it wraps the test, so we hide it only after that, from
    # a hookwrapper which runs between pytest's and ours.  (pytest's is
    # registered after conftests are loaded, so runs first; ours is trylast.)
    pytester.makeconftest("""
import pytest
from _pytest.debugging import pytestPDB

@pytest.hookimpl(hookwrapper=True)
def pytest_pyfunc_call(pyfuncitem):
    init_pdb = pytestPDB.__dict__["_init_pdb"]
    del pytestPDB._init_pdb
    try:
        yield
    finally:
        pytestPDB._init_pdb = init_pdb
""")
    pytester.makepyfile(FAILING_TEST)
    child = pytester.spawn_pytest("-p no:cacheprovider --trace", expect_timeout=30)
    request.addfinalizer(lambda: _close(child))
    child.expect(r"\(Pdb\) ")
    # pytest stops at the start of the @given wrapper, as before
    assert "first line of the body" not in child.before.decode(errors="replace")
    child.sendline("q")
    child.expect(pexpect.EOF)
