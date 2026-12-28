# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""What Hypothesis learns by watching the code under test run.

A `Tracer` collects either or both of two things from the test case it wraps:

* ``branches``: the set of branches taken, for a fuzzer, which wants them from
  every test case and so needs each *execution* of a branch to be cheap.
* ``lines``: the lines run, in the order they first ran, for observability's
  coverage and for the explain phase to compare failing test cases with
  passing ones.

On Python 3.12+ these share one ``sys.monitoring`` tool, which we keep from the
first time we trace anything until the process exits. A ``PY_START`` event
tells us about each code object once, and we give it local events for what we
collect from its file: lines only in the files which observability reports,
unless the explain phase wants them all. We need each line only once, so we
disable every ``LINE`` event as it fires; from Python 3.14, where the two
directions of a branch are separate events, we disable a branch the second time
it is taken. Before the next test case we re-enable them by turning the local
events of those code objects off and on, which unlike ``restart_events()``
doesn't disturb other tools such as coverage.

Those ``LINE`` events stay in place between the test cases of a run, and
`stop_listening_to_lines` takes them off again when it ends, so that we don't
slow down or interfere with whatever the process does next.

Before Python 3.12 we fall back to ``sys.settrace``, and branches are
transitions between lines. We don't trace at all on PyPy without
``sys.monitoring``, where a trace function would cost us the JIT.

We collect nothing while the garbage collector runs. When that happens depends
on what ran earlier, so the finalizers it calls say nothing about the test case.
"""

import atexit
import gc
import os
import subprocess
import sys
import threading
import types
import weakref
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple, Self, TypeAlias

from hypothesis.internal.compat import PYPY
from hypothesis.internal.conjecture.junkdrawer import remove_gc_callback
from hypothesis.internal.escalation import belongs_to, is_hypothesis_file

Line: TypeAlias = tuple[str, int]


class Location(NamedTuple):
    filename: str
    line: int
    # None before Python 3.12, where we only know which line we are on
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

    def __repr__(self) -> str:
        return self.__str__()


_BRANCH_CACHE: dict[
    tuple[str, str],
    dict[tuple[int, int | None], dict[tuple[int, int | None], Branch]],
] = {}

stdlib_path = Path(os.__file__).parent
# We don't want coverage of the machinery which is running the tests. These are
# looked up in sys.modules rather than imported, because none are required.
_TEST_RUNNER_PACKAGES = (
    "_pytest",
    "execnet",
    "pluggy",
    "pytest",
    "sortedcontainers",
    "watchdog",
    "xdist",
)


def is_stdlib_file(fname: str) -> bool:
    # Outside of a virtualenv, site-packages is inside the stdlib's directory.
    path = Path(fname)
    return path.is_relative_to(stdlib_path) and not path.is_relative_to(
        stdlib_path / "site-packages"
    )


@cache
def should_trace_lines(fname: str) -> bool:
    # The explain phase follows control flow through everything but Hypothesis
    # and code generated at runtime, e.g. by compile("def ...", "<string>", "exec")
    return not (is_hypothesis_file(fname) or fname.startswith("<"))


@cache
def _git_repo_root() -> Path:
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


@cache
def should_report_lines(fname: str) -> bool:
    """Whether to include this file in the coverage of an observability report,
    which is (probably most) of the user's code."""
    stdlib_fragment = f"{os.sep}lib{os.sep}python3.{sys.version_info.minor}{os.sep}"
    return (
        should_trace_lines(fname)
        and stdlib_fragment not in fname
        and (path := Path(fname)).is_relative_to(_git_repo_root())
        and "site-packages" not in path.parts
    )


@cache
def should_trace(fname: str) -> bool:
    if (
        is_hypothesis_file(fname)
        # code generated at runtime, such as by dataclasses or <frozen posixpath>
        or (fname.startswith("<") and fname.endswith(">"))
        or is_stdlib_file(fname)
    ):
        return False
    return not any(
        name in sys.modules and belongs_to(sys.modules[name])(fname)
        for name in _TEST_RUNNER_PACKAGES
    )


# id(code): {source_offset: {dest_offset: branch}}. Code objects are slow to hash.
_BRANCHES_BY_OFFSET: dict[int, dict[int, dict[int, Branch]]] = {}


def _resolve_branch(
    code: types.CodeType, source_offset: int, dest_offset: int
) -> Branch | None:  # pragma: no cover  # called by sys.monitoring
    """Find and cache the branch between two offsets, or None if it has no position."""
    positions = list(code.co_positions())
    s_line, _, s_column, _ = positions[source_offset // 2]
    d_line, _, d_column, _ = positions[dest_offset // 2]
    # This happens for some compiler-generated jumps, and for every jump under
    # -X no_debug_ranges.
    if s_line is None or d_line is None or s_column is None or d_column is None:
        return None

    branch = Branch.make(
        Location(code.co_filename, s_line, s_column),
        Location(code.co_filename, d_line, d_column),
    )
    if id(code) not in _BRANCHES_BY_OFFSET:
        _BRANCHES_BY_OFFSET[id(code)] = defaultdict(dict)
        weakref.finalize(code, _BRANCHES_BY_OFFSET.pop, id(code), None)
    _BRANCHES_BY_OFFSET[id(code)][source_offset][dest_offset] = branch
    return branch


# tool_id = 1 is designated for coverage, but we choose a non-reserved id so we
# can co-exist with coverage tools.
TOOL_ID = 3
TOOL_NAME = "hypothesis"

HAS_MONITORING = hasattr(sys, "monitoring")
# Whether we can disable one direction of a branch without losing the other.
CAN_DISABLE_BRANCHES = HAS_MONITORING and hasattr(sys.monitoring.events, "BRANCH_LEFT")
if CAN_DISABLE_BRANCHES:
    _BRANCH_EVENTS = (
        sys.monitoring.events.BRANCH_LEFT,
        sys.monitoring.events.BRANCH_RIGHT,
    )
elif HAS_MONITORING:  # pragma: no cover  # Python 3.12 and 3.13
    _BRANCH_EVENTS = (sys.monitoring.events.BRANCH,)
else:  # pragma: no cover  # Python 3.11
    _BRANCH_EVENTS = ()
_BRANCH_EVENT_SET = sum(_BRANCH_EVENTS)

# What the tracer which is currently running collects, if anything.
_collecting: set[Branch] | None = None
_collecting_lines: dict[Line, None] | None = None
# The thread which is tracing, and how many tracers it has entered.
_owner: int | None = None
_depth = 0
# Which local events we give to each code object we hear about, and whether
# that's for the lines of every file but our own or only those we report.
_local_branches = False
_local_lines = False
_local_all_files = False
# Code objects where we have disabled an event since we last re-enabled them,
# by id because code objects are slow to hash.
_disabled_in: dict[int, types.CodeType] = {}
# Code objects which have local events from us, so that we can take those off. By
# id because code objects which are equal but not identical have separate events.
_events_in: weakref.WeakValueDictionary[int, types.CodeType] = (
    weakref.WeakValueDictionary()
)
_installed = False
_lock = threading.RLock()
# While the garbage collector runs in a thread which is tracing, what to restore
# afterwards: what we were collecting, or before Python 3.12 the trace function.
_paused: Any = None


def _local_events(fname: str) -> int:
    events = _BRANCH_EVENT_SET if _local_branches and should_trace(fname) else 0
    if _local_lines and (
        should_trace_lines(fname) if _local_all_files else should_report_lines(fname)
    ):
        events |= sys.monitoring.events.LINE
    return events


def _pause_for_gc(phase: str, info: dict[str, int]) -> None:
    global _collecting, _collecting_lines, _paused
    if phase != "start" or _paused is not None:
        return
    if HAS_MONITORING:
        if _owner == threading.get_ident():
            _paused = (_collecting, _collecting_lines)
            _collecting = _collecting_lines = None
    else:  # pragma: no cover  # only on Python < 3.12
        trace = sys.gettrace()
        if isinstance(getattr(trace, "__self__", None), Tracer):
            _paused = trace
            sys.settrace(None)


def _resume_after_gc(phase: str, info: dict[str, int]) -> None:
    global _collecting, _collecting_lines, _paused
    if phase != "stop" or _paused is None:
        return
    if HAS_MONITORING:
        _collecting, _collecting_lines = _paused
    else:  # pragma: no cover  # only on Python < 3.12
        sys.settrace(_paused)
    _paused = None


def _add_gc_callbacks() -> None:
    if not PYPY:  # pragma: no branch  # where gc.callbacks are never called
        # Outside any others, so that we don't trace those either. We're never
        # without the callback which resumes while we have the one which pauses.
        gc.callbacks.append(_resume_after_gc)
        gc.callbacks.insert(0, _pause_for_gc)


def _remove_gc_callbacks() -> None:
    if not PYPY:  # pragma: no branch  # where gc.callbacks are never called
        remove_gc_callback(_pause_for_gc)
        remove_gc_callback(_resume_after_gc)


# Nothing can measure the coverage of these callbacks, or of what only they call,
# because sys.monitoring and sys.settrace report nothing from inside a callback.


def _on_py_start(
    code: types.CodeType, instruction_offset: int
) -> object:  # pragma: no cover  # called by sys.monitoring
    if events := _local_events(code.co_filename):
        try:
            sys.monitoring.set_local_events(TOOL_ID, code, events)
        except ValueError:
            # We gave up our tool id, as the interpreter exits, after this event
            # was sent. Whatever we raise would be raised in the code we watch.
            pass
        else:
            _events_in[id(code)] = code
    # Either way, we never need to hear about this code object again.
    return sys.monitoring.DISABLE


def _on_branch(
    code: types.CodeType, source_offset: int, dest_offset: int
) -> object:  # pragma: no cover  # called by sys.monitoring
    collecting = _collecting
    if collecting is None:
        if _paused is not None:
            return None
        _disabled_in[id(code)] = code
        return sys.monitoring.DISABLE
    try:
        branch = _BRANCHES_BY_OFFSET[id(code)][source_offset][dest_offset]
    except KeyError:
        if (branch := _resolve_branch(code, source_offset, dest_offset)) is None:
            return sys.monitoring.DISABLE
    if branch in collecting:
        # The second time in this test case, so it's worth paying to re-enable
        # this event before the next test case, to not hear about it until then.
        _disabled_in[id(code)] = code
        return sys.monitoring.DISABLE
    collecting.add(branch)
    return None


def _on_combined_branch(
    code: types.CodeType, source_offset: int, dest_offset: int
) -> object:  # pragma: no cover  # called by sys.monitoring
    # On Python 3.12 and 3.13, where disabling this would lose the other direction.
    if (collecting := _collecting) is None:
        if _local_branches:
            # Between test cases, where one callback is cheaper than
            # re-enabling every branch in this code object.
            return None
        _disabled_in[id(code)] = code
        return sys.monitoring.DISABLE
    try:
        collecting.add(_BRANCHES_BY_OFFSET[id(code)][source_offset][dest_offset])
    except KeyError:
        if (branch := _resolve_branch(code, source_offset, dest_offset)) is None:
            return sys.monitoring.DISABLE
        collecting.add(branch)
    return None


def _disabling_hides_instructions(
    code: types.CodeType,
) -> bool:  # pragma: no cover  # called by sys.monitoring
    # Before Python 3.14.9 and 3.15.1, disabling a LINE event as it fires means other
    # tools don't get the INSTRUCTION event for the instruction which starts that
    # line. CrossHair would then miss calls which it has to intercept.
    monitoring = sys.monitoring
    return any(
        (monitoring.get_events(tool) | monitoring.get_local_events(tool, code))
        & monitoring.events.INSTRUCTION
        for tool in range(6)
        if tool != TOOL_ID and monitoring.get_tool(tool) is not None
    )


def _on_line(
    code: types.CodeType, line_number: int
) -> object:  # pragma: no cover  # called by sys.monitoring
    fname = code.co_filename
    if not should_trace_lines(fname):
        return sys.monitoring.DISABLE
    if (lines := _collecting_lines) is not None:
        lines[fname, line_number] = None
    elif _paused is not None:
        return None
    if PYPY:
        # where turning local events off and on doesn't re-enable this
        return None
    if _disabling_hides_instructions(code):
        return None
    _disabled_in[id(code)] = code
    return sys.monitoring.DISABLE


def _install() -> bool:
    """Register our callbacks. Returns False if another tool is using our id."""
    global _installed
    if _installed:
        return True
    if sys.monitoring.get_tool(TOOL_ID) is not None:
        return False
    sys.monitoring.use_tool_id(TOOL_ID, TOOL_NAME)
    events = sys.monitoring.events
    sys.monitoring.register_callback(TOOL_ID, events.PY_START, _on_py_start)
    sys.monitoring.register_callback(TOOL_ID, events.LINE, _on_line)
    callback = _on_branch if CAN_DISABLE_BRANCHES else _on_combined_branch
    for event in _BRANCH_EVENTS:
        sys.monitoring.register_callback(TOOL_ID, event, callback)
    sys.monitoring.set_events(TOOL_ID, events.PY_START)
    atexit.register(uninstall)
    _installed = True
    return True


def uninstall() -> None:
    """Give up our tool id, until the next tracer wants it.

    We do this when the interpreter exits, because otherwise we'd be called for
    code which runs after the globals which we use have been cleared.
    """
    global _installed, _local_branches, _local_lines, _local_all_files
    with _lock:
        if not _installed:
            return
        events = sys.monitoring.events
        sys.monitoring.set_events(TOOL_ID, 0)
        for event in (events.PY_START, events.LINE, *_BRANCH_EVENTS):
            sys.monitoring.register_callback(TOOL_ID, event, None)
        # free_tool_id leaves local events in place on Python 3.12 and 3.13
        for code in list(_events_in.values()):
            sys.monitoring.set_local_events(TOOL_ID, code, 0)
        _events_in.clear()
        _disabled_in.clear()
        sys.monitoring.free_tool_id(TOOL_ID)
        atexit.unregister(uninstall)
        _installed = _local_branches = _local_lines = _local_all_files = False


def _reenable() -> None:
    # Another thread might add to this while we work through it.
    while _disabled_in:
        _, code = _disabled_in.popitem()
        sys.monitoring.set_local_events(TOOL_ID, code, 0)
        sys.monitoring.set_local_events(TOOL_ID, code, _local_events(code.co_filename))


def stop_listening_to_lines() -> None:
    """Take our ``LINE`` events off every code object, unless we're still tracing.

    We do this at the end of each run rather than each test case, because the
    next tracer which wants lines will have to restart every tool's events.
    Branch events stay, because a fuzzer wants them from every run.
    """
    global _local_lines, _local_all_files
    with _lock:
        if _depth or not _local_lines:
            return
        _local_lines = _local_all_files = False
        _reenable()
        for key, code in list(_events_in.items()):
            events = _local_events(code.co_filename)
            sys.monitoring.set_local_events(TOOL_ID, code, events)
            if not events:
                del _events_in[key]


def _set_local_events(*, branches: bool, lines: bool, all_files: bool) -> None:
    global _local_branches, _local_lines, _local_all_files
    all_files = lines and all_files
    if (
        (branches and not _local_branches)
        or (lines and not _local_lines)
        or (all_files and not _local_all_files)
    ):
        if lines:
            # Finding this runs a subprocess, which we shouldn't do in a callback.
            _git_repo_root()
        # PY_START is disabled for all the code we've seen, and we need to hear
        # about it again. This disturbs other tools, but only happens when a
        # tracer wants something which the one before it didn't. Code objects
        # lose events which are no longer wanted as those events reach us.
        sys.monitoring.restart_events()
    _local_branches = branches
    _local_lines = lines
    _local_all_files = all_files


class Tracer:
    """Collects what was asked for while it is entered.

    ``.lines`` are those run in the files which observability reports, or with
    ``all_files`` in every file but our own, in the order they first ran. Each
    use starts afresh. Only one thread traces at a time, and a tracer entered
    while another thread is tracing collects nothing.

    A tracer entered inside another on the same thread takes over its branches
    until it exits, but the outer one keeps the lines, so that a test which
    calls another test is explained by everything it ran. On Python 3.12+, a
    tracer entered by a finalizer during garbage collection collects nothing.
    """

    def __init__(
        self, *, lines: bool = False, all_files: bool = False, branches: bool = False
    ) -> None:
        self._want_lines = lines
        self._want_all_files = all_files
        self._want_branches = branches
        self._active = self._collects_lines = False
        self._reset()

    def _reset(self) -> None:
        self.branches: set[Branch] = set()
        self.lines: dict[Line, None] = {}
        self.last: Location | None = None

    @staticmethod
    def can_trace() -> bool:
        if HAS_MONITORING:
            return _installed or sys.monitoring.get_tool(TOOL_ID) is None
        if PYPY:
            return False  # where tracing would cost us the JIT
        # We can't if something else is tracing, such as a debugger or coverage.
        trace = sys.gettrace()  # pragma: no cover  # only on Python < 3.12
        return trace is None or isinstance(  # pragma: no cover
            getattr(trace, "__self__", None), Tracer
        )

    def _trace(
        self, frame: Any, event: str, arg: Any
    ) -> Any:  # pragma: no cover  # only on Python < 3.12
        try:
            fname = frame.f_code.co_filename
            if event == "call":
                if self._collects_lines or should_trace(fname):
                    return self._trace
                return None  # turns off line events for this frame
            if event == "line":
                if self._collects_lines and should_trace_lines(fname):
                    self.lines[fname, frame.f_lineno] = None
                if self._want_branches and should_trace(fname):
                    this = Location(fname, frame.f_lineno, None)
                    if self.last is not None:
                        self.branches.add(Branch.make(self.last, this))
                    self.last = this
        except RecursionError:
            pass
        return None

    def __enter__(self) -> Self:
        global _collecting, _collecting_lines, _owner, _depth
        self._reset()
        self._active = self._collects_lines = False
        lines = self._want_lines
        if not (lines or self._want_branches) or (PYPY and not HAS_MONITORING):
            return self

        if not HAS_MONITORING:  # pragma: no cover  # only on Python < 3.12
            self._previous_trace = sys.gettrace()
            # We only follow lines if nothing else, such as a debugger, is.
            self._collects_lines = lines and self._previous_trace is None
            if self._collects_lines or self._want_branches:
                _add_gc_callbacks()
                sys.settrace(self._trace)
                self._active = True
            return self

        me = threading.get_ident()
        with _lock:
            lines = lines and _collecting_lines is None
            if (
                not (lines or self._want_branches)
                or _owner not in (None, me)
                or _paused is not None
                or not _install()
            ):
                return self
            _owner = me
            if _depth == 0:
                _add_gc_callbacks()
            _depth += 1
            self._active = True
            self._outer = (_collecting, _collecting_lines)

            # including what any tracer outside this one will want afterwards
            _set_local_events(
                branches=self._want_branches or _collecting is not None,
                lines=lines or _collecting_lines is not None,
                all_files=self._want_all_files if lines else _local_all_files,
            )
            _reenable()
            if self._want_branches:
                _collecting = self.branches
            if lines:
                _collecting_lines = self.lines
        return self

    def __exit__(self, *args: object) -> None:
        global _collecting, _collecting_lines, _owner, _depth
        if not self._active:
            return
        self._active = False
        if not HAS_MONITORING:  # pragma: no cover  # only on Python < 3.12
            sys.settrace(self._previous_trace)
            _remove_gc_callbacks()
            return
        with _lock:
            _collecting, _collecting_lines = self._outer
            if self._want_branches and _collecting is not None:
                # so that it hears again about any that we disabled
                _reenable()
            _depth -= 1
            if _depth == 0:
                _owner = None
                _remove_gc_callbacks()
