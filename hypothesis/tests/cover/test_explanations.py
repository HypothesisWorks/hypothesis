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

import pytest

from hypothesis import settings
from hypothesis.internal.scrutineer import (
    explanatory_lines,
    get_explaining_locations,
    make_report,
)

A, B, C, D = ((__file__, i) for i in range(4))
STDLIB = (json.__file__, 1)
SITE_PACKAGES = (pytest.__file__.replace("pytest", "some_package"), 1)
RUNNER = (pytest.__file__.replace("pytest", "_pytest"), 1)


def test_explains_with_the_lines_only_failing_test_cases_ran_in_order():
    traces = {"origin": [frozenset([A, B, C, D]), frozenset([A, B, C])], None: [{A}]}
    # D didn't always run, and A also ran when the test passed
    assert get_explaining_locations(traces, "origin", [A, C, B, D]) == [C, B]
    assert get_explaining_locations(traces, "other", [A, C, B, D]) == []
    assert get_explaining_locations(traces, "origin", []) == []
    # if no test case passed, then every line was only run by failing ones
    del traces[None]
    assert get_explaining_locations(traces, "origin", [A, C, B, D]) == []


def test_explanations_drop_stdlib_locations():
    traces = {"origin": [frozenset([STDLIB, A])], None: [{B}]}
    assert get_explaining_locations(traces, "origin", [STDLIB, A]) == [A]


def test_no_explanation_if_the_first_location_is_unhelpful():
    traces = {"origin": [frozenset([RUNNER, A])], None: [{B}]}
    assert get_explaining_locations(traces, "origin", [RUNNER, A]) == []
    assert get_explaining_locations(traces, "origin", [A, RUNNER]) == [A]


def test_report_shows_the_first_line_and_the_first_in_your_code():
    first, *rest = make_report([A, B])
    assert first == "Explanation:"
    assert rest == [
        "    This is the first line which was always and only run by failing test cases:",
        f"        {__file__}:0",
        "    (and 1 more with settings.verbosity >= verbose)",
    ]
    assert make_report([SITE_PACKAGES, A])[2:] == [
        f"        {SITE_PACKAGES[0]}:1",
        "    and this is the first in your code:",
        f"        {__file__}:0",
    ]
    assert len(make_report([SITE_PACKAGES])) == 3
    assert make_report([]) == []


def test_verbose_report_shows_every_line_in_order():
    report = make_report([B, SITE_PACKAGES, A], verbose=True)
    assert "in this order" in report[1]
    assert report[2:] == [
        f"        {__file__}:1",
        f"        {SITE_PACKAGES[0]}:1",
        f"        {__file__}:0",
    ]


def test_no_explanatory_lines_without_traces():
    # such as before Python 3.12, if a debugger or coverage was already tracing
    assert explanatory_lines({}, "origin", [], settings()) == []
