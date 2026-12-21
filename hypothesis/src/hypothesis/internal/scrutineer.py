# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import re
import sys
import sysconfig
from collections.abc import Iterable
from enum import IntEnum
from functools import lru_cache
from os import sep
from pathlib import Path
from typing import TypeAlias

from hypothesis._settings import Verbosity
from hypothesis.internal.branches import Line, should_report_lines

Trace: TypeAlias = frozenset[Line]


UNHELPFUL_LOCATIONS = (
    # Note: The list is post-processed, so use plain "/" for separator here.
    # Quite rarely, the first always-failing line is in Pytest's internals.
    "/_pytest/**",
    "/pluggy/_*.py",
    # used by pytest for failure formatting in the terminal.
    # seen: pygments/lexer.py, pygments/formatters/, pygments/filter.py.
    "/pygments/*",
    "/conftest.py",
    # syrupy registers a pytest_assertrepr_compare hook, which only runs when
    # assertions fail — making it appear as always-failing-never-passing.
    "/syrupy/__init__.py",
)


def _glob_to_re(locs: Iterable[str]) -> str:
    """Translate a list of glob patterns to a combined regular expression.
    Only the * and ** wildcards are supported, and patterns including special
    characters will only work by chance."""
    # fnmatch.translate is not an option since its "*" consumes path sep
    return "|".join(
        loc.replace(".", re.escape("."))
        .replace("**", r".+")
        .replace("*", r"[^/]+")
        .replace("/", re.escape(sep))
        + r"\Z"  # right anchored
        for loc in locs
    )


def get_explaining_locations(traces, origin, order):
    """The lines which were always and only run by test cases which failed with
    this origin, in the order that the minimal failing example first ran them.

    traces is a dict[interesting_origin | None, set[frozenset[Line]]], of the
    lines run by each test case which failed with that origin, or passed.
    """
    failing = traces.get(origin)
    passing = traces.get(None)
    if not (failing and passing):
        # Without a test case which passed, every line was only run by failures.
        return []
    seen_passing = set().union(*passing)
    always_failing_never_passing = frozenset.intersection(*failing) - seen_passing
    locations = [loc for loc in order if loc in always_failing_never_passing]

    # If the first of them is somewhere unhelpful, such as in how pytest reports
    # a failed assertion, we conclude that the lines which ran don't distinguish
    # this failure, and that the rest are no more helpful.
    filter_regex = re.compile(_glob_to_re(UNHELPFUL_LOCATIONS))
    if locations and filter_regex.search(locations[0][0]):
        return []
    return [
        loc
        for loc in locations
        if not filter_regex.search(loc[0])
        # In addition to UNHELPFUL_LOCATIONS, we drop all stdlib locations.
        and ModuleLocation.from_path(loc[0]) is not ModuleLocation.STDLIB
    ]


# see e.g. https://docs.python.org/3/library/sysconfig.html#posix-user
# for examples of these path schemes
def _stdlib_dirs():
    return {
        Path(sysconfig.get_path("platstdlib")).resolve(),
        Path(sysconfig.get_path("stdlib")).resolve(),
        # Under Pyodide and other embedded pythons, the stdlib is imported from
        # a zipfile on sys.path, which sysconfig doesn't report.
        *(Path(p) for p in sys.path if p.endswith(".zip")),
    }


STDLIB_DIRS = _stdlib_dirs()
SITE_PACKAGES_DIRS = {
    Path(sysconfig.get_path("purelib")).resolve(),
    Path(sysconfig.get_path("platlib")).resolve(),
}


class ModuleLocation(IntEnum):
    LOCAL = 0
    SITE_PACKAGES = 1
    STDLIB = 2

    @classmethod
    @lru_cache(1024)
    def from_path(cls, path: str) -> "ModuleLocation":
        # Check the unresolved path too, since e.g. the stdlib and site-packages
        # of a nixpkgs python3.withPackages environment are directories of
        # symlinks to elsewhere in the nix store.
        paths = {Path(path), Path(path).resolve()}
        # site-packages may be a subdir of stdlib or platlib, so it's important to
        # check is_relative_to for this before the stdlib.
        if any(p.is_relative_to(d) for p in paths for d in SITE_PACKAGES_DIRS):
            return cls.SITE_PACKAGES
        if any(p.is_relative_to(d) for p in paths for d in STDLIB_DIRS):
            return cls.STDLIB
        return cls.LOCAL


def make_report(locations, *, verbose=False):
    """Human-readable report lines for the result of get_explaining_locations."""
    if not locations:
        return []

    def show(location):
        return "        {}:{}".format(*location)

    if verbose:
        return [
            "Explanation:",
            "    These lines were always and only run by failing test cases, in this order:",
            *map(show, locations),
        ]
    report = [
        "Explanation:",
        "    This is the first line which was always and only run by failing test cases:",
        show(locations[0]),
    ]
    in_your_code = next(
        (
            loc
            for loc in locations
            if ModuleLocation.from_path(loc[0]) is ModuleLocation.LOCAL
        ),
        locations[0],
    )
    if in_your_code != locations[0]:
        report += ["    and this is the first in your code:", show(in_your_code)]
    if hidden := len(locations) - (2 if in_your_code != locations[0] else 1):
        report.append(f"    (and {hidden} more with settings.verbosity >= verbose)")
    return report


def explanatory_lines(traces, origin, order, settings):
    return make_report(
        get_explaining_locations(traces, origin, order),
        verbose=settings.verbosity >= Verbosity.verbose,
    )


# beware the code below; we're using some heuristics to make a nicer report...


def tractable_coverage_report(lines: Iterable[Line]) -> dict[str, list[int]]:
    """Report a simple coverage map which is (probably most) of the user's code."""
    coverage: dict = {}
    for file, line in lines:
        if should_report_lines(file):
            coverage.setdefault(file, set()).add(line)
    return {k: sorted(v) for k, v in coverage.items()}
