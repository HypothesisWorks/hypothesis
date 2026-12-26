# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import subprocess
import sys

from tests.common.utils import skipif_emscripten

pytest_plugins = "pytester"

MULTI_FAILURE_TEST = """
from hypothesis import given, settings, strategies as st

@settings(database=None)
@given(st.integers())
def test_multi(x):
    if x > 100:
        raise ValueError("big")
    if x < -100:
        raise TypeError("small")
"""


@skipif_emscripten
def test_pdb_postmortem_lands_in_test_body_for_multiple_failures(pytester):
    test_file = pytester.makepyfile(test_multi=MULTI_FAILURE_TEST)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--pdb",
            str(test_file),
        ],
        input="w\nq\n",
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=60,
        check=False,
    )
    output = result.stdout + result.stderr
    assert (
        '-> raise ValueError("big")' in output
        or '-> raise TypeError("small")' in output
    ), output
    assert "> " in output
    # Ensure pdb did not stop at the @given decorator line.
    for line in output.splitlines():
        if line.startswith("> "):
            assert "test_multi.py" in line
    assert "\n> " in output
    pdb_current_idx = output.rfind("\n> ")
    pdb_snippet = "\n".join(output[pdb_current_idx:].lstrip("\n").splitlines()[:2])
    assert "@given" not in pdb_snippet, pdb_snippet
    assert (
        'raise ValueError("big")' in pdb_snippet
        or 'raise TypeError("small")' in pdb_snippet
    ), pdb_snippet
