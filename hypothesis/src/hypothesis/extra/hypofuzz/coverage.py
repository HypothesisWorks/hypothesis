# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Adaptive fuzzing for property-based tests using Hypothesis."""

import os
import sys
import types
import weakref
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

import _pytest
import pluggy
import pytest
import sortedcontainers

import hypothesis
from hypothesis.extra import hypofuzz
from hypothesis.internal.escalation import belongs_to

# (start_file, end_file): {start: {end: branch}}
_BRANCH_CACHE: dict[
    tuple[str, str],
    dict[tuple[int, int | None], dict[tuple[int, int | None], "Branch"]],
] = {}


# NamedTuple is ~2x faster to instantiate and uses ~3% less memory than a slotted
# dataclass. We're storing a *lot* of branches, so this is worthwhile.
class Location(NamedTuple):
    filename: str
    line: int
    # column might be None if we're on pre-3.12
    column: int | None


# Branch.make interns branches, so they can be hashed and compared by identity.
# Hashing nested tuples would otherwise dominate the cost of tracing.
@dataclass(frozen=True, eq=False, slots=True)
class Branch:
    start: Location
    end: Location

    @staticmethod
    def make(start: Location, end: Location) -> "Branch":
        start_file = start.filename
        start_key = (start.line, start.column)
        end_file = end.filename
        end_key = (end.line, end.column)
        try:
            return _BRANCH_CACHE[start_file, end_file][start_key][end_key]
        except KeyError:
            # setdefault, so that racing threads all get the same instance.
            return (
                _BRANCH_CACHE.setdefault((start_file, end_file), {})
                .setdefault(start_key, {})
                .setdefault(end_key, Branch(start, end))
            )

    def __str__(self) -> str:
        location1 = f"{self.start[1]}:{self.start[2]}"
        location2 = f"{self.end[1]}:{self.end[2]}"
        if self.start[0] == self.end[0]:
            return f"{self.start[0]}:{location1}::{location2}"
        return f"{self.start[0]}:{location1}::{self.end[0]}:{location2}"

    # __repr__ = __str__ triggers a mypy bug (?)
    def __repr__(self) -> str:
        return self.__str__()


is_hypothesis_file = belongs_to(hypothesis)
is_hypofuzz_file = belongs_to(hypofuzz)
is_pluggy_file = belongs_to(pluggy)
is_pytest_file = belongs_to(pytest)
is__pytest_file = belongs_to(_pytest)
is_sortedcontainers_file = belongs_to(sortedcontainers)
is_watchdog_file: Callable[[str], bool] | None = None
try:
    import watchdog
except ImportError:  # no wheels for some platforms, such as emscripten
    pass
else:
    is_watchdog_file = belongs_to(watchdog)


stdlib_path = Path(os.__file__).parent


def is_stdlib_file(fname: str) -> bool:
    # Outside of a virtualenv, site-packages is inside the stdlib's directory.
    path = Path(fname)
    return path.is_relative_to(stdlib_path) and not path.is_relative_to(
        stdlib_path / "site-packages"
    )


def is_generated_file(fname: str) -> bool:
    # some examples:
    # <frozen posixpath>
    # <attrs generated init hypothesis.internal.conjecture.choice.ChoiceNode>
    return fname.startswith("<") and fname.endswith(">")


@cache
def should_trace(fname: str) -> bool:
    return not (
        is_hypothesis_file(fname)
        or is_hypofuzz_file(fname)
        or is_stdlib_file(fname)
        or is_generated_file(fname)
        or is_pluggy_file(fname)
        or is_pytest_file(fname)
        or is__pytest_file(fname)
        or is_sortedcontainers_file(fname)
        or (is_watchdog_file is not None and is_watchdog_file(fname))
    )


# id(code): {source_offset: {dest_offset: branch}}. Code objects are slow to hash.
_BRANCHES_BY_OFFSET: dict[int, dict[int, dict[int, Branch]]] = {}


def _resolve_branch(
    code: types.CodeType, source_offset: int, dest_offset: int
) -> Branch | None:
    """Find and cache the branch between two offsets, or None if we don't trace it."""
    if not should_trace(code.co_filename):
        return None

    # I *think* that all bytecode offsets are multiples of 2 nowadays, though
    # I'm not sure when this changed. 3.6 moved to 16bit (2 byte) "wordcode",
    # https://docs.python.org/3/whatsnew/3.6.html (grep for wordcode), but
    # this comment implies 3.10 instead, though that may be specific to
    # co_positions:
    # https://github.com/python/cpython/blob/281fc338fdf57ef119e213bf1b2c7722
    # 61c359c1/Lib/inspect.py#L1555-L1560
    #
    # Either way, we're on 3.12+ if this function gets called.
    assert source_offset % 2 == 0
    assert dest_offset % 2 == 0
    positions = list(code.co_positions())  # new in 3.11
    s_start_line, _s_end_line, s_start_column, _s_end_column = positions[
        source_offset // 2
    ]
    d_start_line, _d_end_line, d_start_column, _d_end_column = positions[
        dest_offset // 2
    ]
    # if anything is None, skip this branch. This can happen for various reasons.
    # Most notably with -X no_debug_ranges, in which case we will get *zero*
    # position information.
    if (
        s_start_line is None
        or d_start_line is None
        or s_start_column is None
        or d_start_column is None
    ):
        return None

    source = Location(code.co_filename, s_start_line, s_start_column)
    dest = Location(code.co_filename, d_start_line, d_start_column)
    branch = Branch.make(source, dest)

    if id(code) not in _BRANCHES_BY_OFFSET:
        _BRANCHES_BY_OFFSET[id(code)] = defaultdict(dict)
        weakref.finalize(code, _BRANCHES_BY_OFFSET.pop, id(code), None)
    _BRANCHES_BY_OFFSET[id(code)][source_offset][dest_offset] = branch
    return branch


# use 3.12's sys.monitoring where possible, and sys.settrace otherwise.
class CoverageCollector:
    """Collect coverage data as a context manager.

    The context manager can be reused; each use updates the ``.branches``
    attribute which will be reset on next use.
    """

    # tool_id = 1 is designated for coverage, but we intentionally choose a
    # non-reserved tool id so we can co-exist with coverage tools.
    # out of an abundance of caution, we also avoid conflicting with hypothesis'
    # tool_id = 3, thought I don't expect this to be problematic.
    #
    # CrossHair also uses tool_id = 4, and keeps it after its first use, so we
    # fall back to the (in practice unused) optimizer id after a solver session.
    tool_ids: tuple[int, ...] = (4, 5)
    tool_id: int = 4
    tool_name: str = "hypofuzz"

    if sys.version_info[:2] >= (3, 12):
        events = {
            sys.monitoring.events.BRANCH: "trace_branch",
        }

    def __init__(self) -> None:
        self.branches: set[Branch] = set()
        self.last: Location | None = None

    def trace_pre_312(self, frame: Any, event: Any, arg: Any) -> Any:
        fname = frame.f_code.co_filename
        if not should_trace(fname):
            return None  # turns off line events for this frame
        if event == "line":
            this = Location(fname, frame.f_lineno, None)
            if self.last is not None:
                self.branches.add(Branch.make(self.last, this))
            self.last = this
        return self.trace_pre_312

    def trace_branch(
        self, code: types.CodeType, source_offset: int, dest_offset: int
    ) -> None:
        try:
            self.branches.add(_BRANCHES_BY_OFFSET[id(code)][source_offset][dest_offset])
        except KeyError:
            if (branch := _resolve_branch(code, source_offset, dest_offset)) is None:
                return sys.monitoring.DISABLE  # type: ignore
            self.branches.add(branch)

    def __enter__(self) -> "CoverageCollector":
        self.last = None
        self.branches = set()

        if sys.version_info[:2] < (3, 12):
            self.prev_trace = sys.gettrace()
            sys.settrace(self.trace_pre_312)
            return self

        free = [i for i in self.tool_ids if sys.monitoring.get_tool(i) is None]
        assert free, (
            f"tool ids {self.tool_ids} already registered by tools "
            f"{[sys.monitoring.get_tool(i) for i in self.tool_ids]}"
        )
        self.tool_id = free[0]
        sys.monitoring.use_tool_id(self.tool_id, self.tool_name)
        sys.monitoring.set_events(self.tool_id, sum(self.events.keys()))
        for event, callback_name in self.events.items():
            callback = getattr(self, callback_name)
            sys.monitoring.register_callback(self.tool_id, event, callback)

        return self

    def __exit__(self, *args: object) -> None:
        if sys.version_info[:2] < (3, 12):
            sys.settrace(self.prev_trace)
            return

        sys.monitoring.free_tool_id(self.tool_id)
        for event in self.events:
            sys.monitoring.register_callback(self.tool_id, event, None)
