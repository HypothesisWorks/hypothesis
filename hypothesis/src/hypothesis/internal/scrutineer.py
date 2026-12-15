# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import functools
import os
import re
import subprocess
import sys
import sysconfig
import threading
import types
from collections import defaultdict
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from enum import IntEnum
from functools import lru_cache, reduce
from os import sep
from pathlib import Path
from typing import Self, TypeAlias

from hypothesis._settings import Phase, Verbosity
from hypothesis.internal.compat import PYPY
from hypothesis.internal.escalation import is_hypothesis_file

Location: TypeAlias = tuple[str, int]
Branch: TypeAlias = tuple[Location | None, Location]
Trace: TypeAlias = frozenset[Branch]


@functools.cache
def should_trace_file(fname: str) -> bool:  # pragma: no cover
    # fname.startswith("<") indicates runtime code-generation via compile,
    # e.g. compile("def ...", "<string>", "exec") in e.g. attrs methods.
    return not (is_hypothesis_file(fname) or fname.startswith("<"))


# where possible, we'll use 3.12's new sys.monitoring module for low-overhead
# coverage instrumentation; on older python versions we'll use sys.settrace.
# tool_id = 1 is designated for coverage, but we intentionally choose a
# non-reserved tool id so we can co-exist with coverage tools.
MONITORING_TOOL_ID = 3
if hasattr(sys, "monitoring"):  # pragma: no branch  # always true on Python >= 3.12
    MONITORING_EVENTS = {sys.monitoring.events.LINE: "trace_line"}


class Tracer:
    """A super-simple branch coverage tracer."""

    __slots__ = (
        "_branches",
        "_monitoring_session",
        "_previous_location",
        "_should_trace",
        "_tried_and_failed_to_trace",
    )

    def __init__(self, *, should_trace: bool) -> None:
        self._branches: set[Branch] = set()
        self._previous_location: Location | None = None
        self._tried_and_failed_to_trace = False
        self._monitoring_session: _MonitoringSession | None = None
        self._should_trace = should_trace and self.can_trace()

    @staticmethod
    def can_trace() -> bool:
        if PYPY:
            return False
        if hasattr(sys, "monitoring"):
            if (session := _current_session()) is not None and session.registered:
                return session.tracer is None
            return sys.monitoring.get_tool(MONITORING_TOOL_ID) is None
        return sys.gettrace() is None  # pragma: no cover  # only on Python < 3.12

    @property
    def branches(self) -> Trace:
        return frozenset(self._branches)

    def trace(self, frame, event, arg):  # pragma: no cover  # only on Python < 3.12
        try:
            if event == "call":
                return self.trace
            elif event == "line":
                fname = frame.f_code.co_filename
                if should_trace_file(fname):
                    current_location = (fname, frame.f_lineno)
                    self._branches.add((self._previous_location, current_location))
                    self._previous_location = current_location
        except RecursionError:
            pass

    def trace_line(
        self, code: types.CodeType, line_number: int
    ) -> None:  # pragma: no cover
        # sys.monitoring callbacks do not fire for other monitoring tools, so coverage.py
        # can't see this function.
        fname = code.co_filename
        if not should_trace_file(fname):
            # this function is only called on 3.12+, but we want to avoid an
            # assertion to that effect for performance.
            return sys.monitoring.DISABLE  # type: ignore

        current_location = (fname, line_number)
        self._branches.add((self._previous_location, current_location))
        self._previous_location = current_location

    def __enter__(self) -> "Self":
        self._tried_and_failed_to_trace = False

        if not self._should_trace:
            return self

        if not hasattr(sys, "monitoring"):  # pragma: no cover  # only on Python < 3.12
            sys.settrace(self.trace)
            return self

        if (session := _current_session()) is not None:
            if not session.registered:
                if not _register_monitoring(session):  # pragma: no cover
                    # see the race condition below
                    self._tried_and_failed_to_trace = True
                    return self
                session.registered = True
            session.tracer = self
            self._monitoring_session = session
            return self

        if not _register_monitoring(self):  # pragma: no cover
            # another thread may have registered a tool for MONITORING_TOOL_ID
            # since we checked in can_trace; this is a rare race condition.
            self._tried_and_failed_to_trace = True
        return self

    def __exit__(self, *args, **kwargs):
        if not self._should_trace:
            return

        if not hasattr(sys, "monitoring"):  # pragma: no cover  # only on Python < 3.12
            sys.settrace(None)
            return

        if self._tried_and_failed_to_trace:
            return  # pragma: no cover  # only true after the race in __enter__ above

        if (session := self._monitoring_session) is not None:
            session.tracer = None
            self._monitoring_session = None
            return

        _release_monitoring()


def _register_monitoring(owner: object) -> bool:
    try:
        sys.monitoring.use_tool_id(MONITORING_TOOL_ID, "scrutineer")
    except ValueError:  # pragma: no cover
        return False

    for event, callback_name in MONITORING_EVENTS.items():
        sys.monitoring.set_events(MONITORING_TOOL_ID, event)
        callback = getattr(owner, callback_name)
        sys.monitoring.register_callback(MONITORING_TOOL_ID, event, callback)
    return True


def _release_monitoring() -> None:
    # work around free_tool_id not clearing events and callbacks on 3.12 and 3.13.
    # These set_events and register_callback lines can be removed when we drop support
    # for 3.13. See https://github.com/python/cpython/issues/111963.
    sys.monitoring.set_events(MONITORING_TOOL_ID, 0)
    for event in MONITORING_EVENTS:
        sys.monitoring.register_callback(MONITORING_TOOL_ID, event, None)

    sys.monitoring.free_tool_id(MONITORING_TOOL_ID)


class _MonitoringSession:
    """Keeps the sys.monitoring registration of scrutineer alive across the
    Tracer contexts of a test run, which only swap the active tracer.

    Registering for every test case is costly: it re-instruments the code that
    runs, and re-enables the locations we have disabled."""

    __slots__ = ("owner", "registered", "tracer")

    def __init__(self) -> None:
        self.owner = threading.get_ident()
        self.registered = False
        self.tracer: Tracer | None = None

    def trace_line(
        self, code: types.CodeType, line_number: int
    ) -> None:  # pragma: no cover
        # See Tracer.trace_line. Lines that run between test cases, when there
        # is no active tracer, must not be disabled if they might be traced.
        fname = code.co_filename
        if not should_trace_file(fname):
            return sys.monitoring.DISABLE  # type: ignore
        if (tracer := self.tracer) is not None:
            current_location = (fname, line_number)
            tracer._branches.add((tracer._previous_location, current_location))
            tracer._previous_location = current_location


_session: _MonitoringSession | None = None
_session_lock = threading.Lock()


def _current_session() -> _MonitoringSession | None:
    session = _session
    if session is None or session.owner != threading.get_ident():
        return None
    return session


@contextmanager
def monitoring_session() -> Generator[None, None, None]:
    """Share a single sys.monitoring registration between all the tracers
    of a test run on this thread, from the first one until the end of the run."""
    global _session
    session = None
    if hasattr(sys, "monitoring") and not PYPY:  # pragma: no branch
        with _session_lock:
            if _session is None:
                session = _session = _MonitoringSession()
    if session is None:
        # nested in, or concurrent with, another session
        yield
        return

    try:
        yield
    finally:
        _session = None
        if session.registered:
            _release_monitoring()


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


def get_explaining_locations(traces):
    # Traces is a dict[interesting_origin | None, set[frozenset[tuple[str, int]]]]
    # Each trace in the set might later become a Counter instead of frozenset.
    if not traces:
        return {}

    unions = {origin: set().union(*values) for origin, values in traces.items()}
    seen_passing = {None}.union(*unions.pop(None, set()))

    always_failing_never_passing = {
        origin: reduce(set.intersection, [set().union(*v) for v in values])
        - seen_passing
        for origin, values in traces.items()
        if origin is not None
    }

    # Build the observed parts of the control-flow graph for each origin
    cf_graphs = {origin: defaultdict(set) for origin in unions}
    for origin, seen_arcs in unions.items():
        for src, dst in seen_arcs:
            cf_graphs[origin][src].add(dst)
        assert cf_graphs[origin][None], "Expected start node with >=1 successor"

    # For each origin, our explanation is the always_failing_never_passing lines
    # which are reachable from the start node (None) without passing through another
    # AFNP line.  So here's a whatever-first search with early stopping:
    explanations = defaultdict(set)
    for origin in unions:
        queue = {None}
        seen = set()
        while queue:
            assert queue.isdisjoint(seen), f"Intersection: {queue & seen}"
            src = queue.pop()
            seen.add(src)
            if src in always_failing_never_passing[origin]:
                explanations[origin].add(src)
            else:
                queue.update(cf_graphs[origin][src] - seen)

    # The last step is to filter out explanations that we know would be uninformative.
    # When this is the first AFNP location, we conclude that Scrutineer missed the
    # real divergence (earlier in the trace) and drop that unhelpful explanation.
    filter_regex = re.compile(_glob_to_re(UNHELPFUL_LOCATIONS))
    return {
        origin: {
            loc
            for loc in afnp_locs
            if not filter_regex.search(loc[0])
            # In addition to UNHELPFUL_LOCATIONS, we drop all stdlib locations.
            and ModuleLocation.from_path(loc[0]) is not ModuleLocation.STDLIB
        }
        for origin, afnp_locs in explanations.items()
    }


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

EXPLANATION_STUB = (
    "Explanation:",
    "    These lines were always and only run by failing test cases:",
)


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


# show local files first, then site-packages, then stdlib
def _sort_key(path: str, lineno: int) -> tuple[int, str, int]:
    return (ModuleLocation.from_path(path), path, lineno)


def make_report(explanations, *, cap_lines_at=5):
    report = defaultdict(list)
    for origin, locations in explanations.items():
        locations = list(locations)
        locations.sort(key=lambda v: _sort_key(v[0], v[1]))
        report_lines = [f"        {fname}:{lineno}" for fname, lineno in locations]
        if len(report_lines) > cap_lines_at + 1:
            msg = "        (and {} more with settings.verbosity >= verbose)"
            report_lines[cap_lines_at:] = [msg.format(len(report_lines[cap_lines_at:]))]
        if report_lines:  # We might have filtered out every location as uninformative.
            report[origin] = list(EXPLANATION_STUB) + report_lines
    return report


def explanatory_lines(traces, settings):
    if Phase.explain in settings.phases and sys.gettrace() and not traces:
        return defaultdict(list)
    # Return human-readable report lines summarising the traces
    explanations = get_explaining_locations(traces)
    max_lines = 5 if settings.verbosity <= Verbosity.normal else float("inf")
    return make_report(explanations, cap_lines_at=max_lines)


# beware the code below; we're using some heuristics to make a nicer report...


@functools.lru_cache
def _get_git_repo_root() -> Path:
    try:
        where = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            check=True,
            timeout=10,
            capture_output=True,
            text=True,
            encoding="utf-8",
        ).stdout.strip()
    except Exception:  # pragma: no cover
        return Path().absolute().parents[-1]
    else:
        return Path(where)


def tractable_coverage_report(trace: Trace) -> dict[str, list[int]]:
    """Report a simple coverage map which is (probably most) of the user's code."""
    coverage: dict = {}
    t = dict(trace)
    for file, line in set(t.keys()).union(t.values()) - {None}:  # type: ignore
        coverage.setdefault(file, set()).add(line)
    stdlib_fragment = f"{os.sep}lib{os.sep}python3.{sys.version_info.minor}{os.sep}"
    return {
        k: sorted(v)
        for k, v in coverage.items()
        if stdlib_fragment not in k
        and (p := Path(k)).is_relative_to(_get_git_repo_root())
        and "site-packages" not in p.parts
    }
