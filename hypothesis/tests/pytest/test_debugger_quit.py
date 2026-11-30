# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import pytest

from hypothesis.internal.compat import WINDOWS

from tests.common.utils import skipif_emscripten

pytest_plugins = "pytester"

pexpect = pytest.importorskip("pexpect")

BREAKPOINT_IN_TEST = """
from hypothesis import given, settings, strategies as st

@settings(database=None)
@given(st.integers())
def test_with_breakpoint(x):
    if abs(x) > 100:
        breakpoint()
    assert abs(x) < 1000
"""


@skipif_emscripten
@pytest.mark.skipif(WINDOWS, reason="pexpect.spawn not supported on Windows")
# pexpect forks, and 3.15 warns about forking from a process with threads in it,
# which we are under xdist.
@pytest.mark.filterwarnings("ignore:.*is multi-threaded.*:DeprecationWarning")
def test_quitting_pdb_does_not_shrink(pytester):
    # Before quitting pdb raised pytest's Exit exception, which Hypothesis
    # treated as a test failure: it would start shrinking, hitting the
    # breakpoint again on every shrink attempt.
    pytester.makepyfile(BREAKPOINT_IN_TEST)
    child = pytester.spawn_pytest("-p no:cacheprovider", expect_timeout=30)
    try:
        child.expect(r"\(Pdb\) ")
        child.sendline("q")
        index = child.expect([r"\(Pdb\) ", pexpect.EOF])
    finally:
        child.close(force=True)
    assert index == 1, "pdb prompt reappeared after quitting"
    assert "Quitting debugger" in child.before.decode(errors="replace")
