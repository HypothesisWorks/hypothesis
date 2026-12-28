# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import gc
import os
import sys
import textwrap
import threading
import types
from types import SimpleNamespace

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis.internal import branches
from hypothesis.internal.branches import Branch, Location, Tracer
from hypothesis.internal.compat import FREE_THREADED_CPYTHON, PYPY
from hypothesis.internal.observability import Coverage, ObservabilityConfig

from tests.common.utils import skipif_emscripten

pytestmark = pytest.mark.skipif(
    settings.get_current_profile_name() == "threading",
    reason="only one thread can trace at a time",
)

needs_monitoring = pytest.mark.skipif(
    not branches.HAS_MONITORING, reason="needs sys.monitoring"
)


def source_to_trace(x):
    if x:
        return 1
    return 2


def loop(n):
    total = 0
    for i in range(n):
        if i % 2:
            total += i
    return total


def branch_offsets(code):
    """The (source, destination) offsets of each branch taken in code."""
    seen = []
    monitoring = sys.monitoring
    tool = monitoring.DEBUGGER_ID
    monitoring.use_tool_id(tool, "test")
    try:
        for event in branches._BRANCH_EVENTS:
            monitoring.register_callback(
                tool, event, lambda c, src, dst: seen.append((src, dst))
            )
        monitoring.set_local_events(tool, code, branches._BRANCH_EVENT_SET)
        source_to_trace(True)
        source_to_trace(False)
    finally:
        monitoring.set_local_events(tool, code, 0)
        monitoring.free_tool_id(tool)
    return seen


def within(collected, function):
    """The branches which are inside function, as our callbacks also hear about
    the branches of whichever test is calling them."""
    code = function.__code__
    lines = {line for _, _, line in code.co_lines() if line is not None}
    # copied, because iterating here is itself a branch which might be collected
    return {
        branch
        for branch in frozenset(collected)
        if branch.start.filename == code.co_filename and branch.start.line in lines
    }


def test_branches_are_interned():
    a = Branch.make(Location("f.py", 1, 2), Location("f.py", 3, 4))
    b = Branch.make(Location("f.py", 1, 2), Location("f.py", 3, 4))
    assert a is b
    assert str(a) == "f.py:1:2::3:4"
    other = Branch.make(Location("f.py", 1, 2), Location("g.py", 3, 4))
    assert str(other) == "f.py:1:2::g.py:3:4"


locations = st.builds(Location)


def test_branch_str_same_file():
    branch = Branch(("a", 2, 3), ("a", 5, 6))
    assert str(branch) == "a:2:3::5:6"


def test_branch_str_different_file():
    branch = Branch(("a", 2, 3), ("b", 5, 6))
    assert str(branch) == "a:2:3::b:5:6"


@needs_monitoring
def test_branch_cache_does_not_outlive_code():
    if sys.monitoring.get_tool(sys.monitoring.COVERAGE_ID) is not None:
        pytest.skip("coverage keeps every code object alive")
    if FREE_THREADED_CPYTHON or PYPY:
        pytest.skip("code objects aren't freed as soon as we drop them")
    # Successive code objects here are likely to have the same id.
    for i in range(20):
        code = compile("if x: x = 2", f"/generated_{i}.py", "exec")
        with Tracer(branches=True) as collector:
            exec(code, {"x": 1})
        assert code.co_filename in {b.start.filename for b in collector.branches}
        key = id(code)
        del code
        assert key not in branches._BRANCHES_BY_OFFSET


def test_should_trace():
    assert branches.should_trace(__file__)
    assert not branches.should_trace(branches.__file__)
    assert not branches.should_trace(os.__file__)
    assert not branches.should_trace(pytest.__file__)
    assert not branches.should_trace("<frozen posixpath>")
    assert branches.should_trace("/somewhere/else/user_code.py")
    # outside of a virtualenv, installed packages live inside the stdlib directory
    site_packages = branches.stdlib_path / "site-packages" / "user_code.py"
    assert branches.should_trace(str(site_packages))
    # explaining a failure might take us through any code but our own
    assert branches.should_trace_lines(os.__file__)
    assert not branches.should_trace_lines(branches.__file__)
    assert not branches.should_trace_lines("<string>")


@needs_monitoring
def test_collects_the_branches_of_each_use():
    tracer = Tracer(branches=True)
    with tracer:
        source_to_trace(True)
    first = within(tracer.branches, source_to_trace)
    with tracer:
        source_to_trace(False)
    second = within(tracer.branches, source_to_trace)
    assert first
    assert second
    assert first.isdisjoint(second)


@needs_monitoring
def test_hot_branches_are_collected_again_by_the_next_use():
    tracer = Tracer(branches=True)
    seen = []
    for _ in range(3):
        with tracer:
            loop(100)
        seen.append(within(tracer.branches, loop))
    assert len(seen[0]) >= 4
    assert seen[0] == seen[1] == seen[2]


@needs_monitoring
def test_inner_tracer_takes_over_until_it_exits():
    with Tracer(branches=True) as outer:
        with Tracer(branches=True) as inner:
            source_to_trace(True)
        source_to_trace(False)
    inner_branches = within(inner.branches, source_to_trace)
    outer_branches = within(outer.branches, source_to_trace)
    assert inner_branches
    assert outer_branches
    assert inner_branches.isdisjoint(outer_branches)


def test_disabled_tracer_collects_nothing():
    with Tracer() as tracer:
        source_to_trace(True)
    assert not tracer.branches


class Finalized:
    def __init__(self, finalizer):
        self.cycle = self
        self.finalizer = finalizer

    def __del__(self):
        self.finalizer()


@pytest.fixture
def no_automatic_gc():
    gc.collect()
    gc.disable()
    yield
    gc.enable()


needs_gc_callbacks = pytest.mark.skipif(
    PYPY, reason="has no gc.callbacks, or never calls them"
)


@needs_gc_callbacks
@pytest.mark.usefixtures("no_automatic_gc")
@pytest.mark.skipif(
    not Tracer.can_trace(), reason="something else is using sys.settrace"
)
def test_collects_nothing_from_finalizers():
    nested = Tracer(branches=True, lines=True)
    finalized = []

    def finalizer():
        with nested:
            loop(10)
        loop(10)
        source_to_trace(True)
        finalized.append(True)

    callbacks = list(gc.callbacks)
    Finalized(finalizer)
    with Tracer(branches=True, lines=True) as tracer:
        gc.collect()
        # ran in the finalizer too, which mustn't stop us from hearing about it
        source_to_trace(True)
    assert finalized
    assert gc.callbacks == callbacks
    if branches.HAS_MONITORING:
        assert not nested.branches
        assert not nested.lines.keys()
    assert not within(tracer.branches, loop)
    assert not tracer.lines.keys() & lines_of(loop)
    assert within(tracer.branches, source_to_trace)
    assert tracer.lines.keys() & lines_of(source_to_trace)


@needs_monitoring
@needs_gc_callbacks
@skipif_emscripten
@pytest.mark.usefixtures("no_automatic_gc")
def test_gc_in_another_thread_does_not_stop_us_collecting():
    seen = []
    Finalized(lambda: seen.append((branches._collecting, branches._paused)))
    with Tracer(branches=True) as tracer:
        thread = threading.Thread(target=gc.collect)
        thread.start()
        thread.join()
    assert seen == [(tracer.branches, None)]


def test_falls_back_to_tracing_lines_without_monitoring(monkeypatch):
    monkeypatch.setattr(branches, "HAS_MONITORING", False)
    previous = sys.gettrace()
    with Tracer(branches=True) as tracer:
        source_to_trace(True)
    assert sys.gettrace() is previous
    # the line tracer may not be called at all, if coverage is measuring us
    assert all(branch.start.column is None for branch in within(tracer.branches, loop))


# sys.monitoring callbacks and trace functions are invisible to coverage, so we
# also call each of ours directly.


def frame(filename, lineno):
    return SimpleNamespace(
        f_code=SimpleNamespace(co_filename=filename), f_lineno=lineno
    )


def line_events(code=None):
    if code is None:
        events = sys.monitoring.get_events(branches.TOOL_ID)
    else:
        events = sys.monitoring.get_local_events(branches.TOOL_ID, code)
    return bool(events & sys.monitoring.events.LINE)


def lines_of(function):
    code = function.__code__
    return {(code.co_filename, line) for _, _, line in code.co_lines() if line} - {
        (code.co_filename, code.co_firstlineno)
    }


@needs_monitoring
def test_collects_the_lines_of_each_use():
    tracer = Tracer(lines=True)
    seen = []
    for _ in range(3):
        with tracer:
            loop(100)
            # we hear about each line once, so don't need to hear about them all
            assert not line_events()
        seen.append(tracer.lines.keys() & lines_of(loop))
        assert not tracer.branches
    assert seen[0] == seen[1] == seen[2] == lines_of(loop)
    assert line_events(loop.__code__)


@needs_monitoring
def test_collects_lines_in_the_order_they_first_ran():
    with Tracer(lines=True) as tracer:
        loop(3)
    ours = [line for line in tracer.lines if line in lines_of(loop)]
    assert ours == sorted(ours)
    assert len(ours) > 2


@needs_monitoring
def test_collects_lines_while_something_else_traces():
    # such as a debugger, or coverage on Python 3.11
    previous = sys.gettrace()
    sys.settrace(lambda frame, event, arg: None)
    try:
        with Tracer(lines=True) as tracer:
            source_to_trace(True)
    finally:
        sys.settrace(previous)
    assert lines_of(source_to_trace) & tracer.lines.keys()


@needs_monitoring
@skipif_emscripten  # where we can't tell the standard library from user code
def test_collects_lines_in_all_files_on_request():
    def lines_in_textwrap(**kwargs):
        with Tracer(lines=True, **kwargs) as tracer:
            textwrap.shorten("some words to shorten", 10)
        return {line for line in tracer.lines if line[0] == textwrap.__file__}

    assert not lines_in_textwrap()
    assert lines_in_textwrap(all_files=True)
    if PYPY:
        return  # where we can't disable the events which would tell us to stop
    # and it stops hearing about them when nobody wants them
    lines_in_textwrap()
    assert not lines_in_textwrap()
    assert not line_events(textwrap.shorten.__code__)


@needs_monitoring
def test_code_loses_the_events_which_nobody_wants():
    code = loop.__code__

    def local_events():
        return sys.monitoring.get_local_events(branches.TOOL_ID, code)

    with Tracer(lines=True):
        loop(10)
    assert local_events() == sys.monitoring.events.LINE
    for _ in range(2):
        with Tracer(branches=True) as tracer:
            loop(10)
    assert local_events() == branches._BRANCH_EVENT_SET
    assert within(tracer.branches, loop)
    with Tracer(lines=True, branches=True) as tracer:
        loop(10)
    assert lines_of(loop) <= tracer.lines.keys()
    assert within(tracer.branches, loop)
    assert local_events() == sys.monitoring.events.LINE | branches._BRANCH_EVENT_SET
    branches.stop_listening_to_lines()
    # a fuzzer wants branches from the next run too
    assert local_events() == branches._BRANCH_EVENT_SET
    with Tracer(lines=True) as tracer:
        loop(10)
        branches.stop_listening_to_lines()  # does nothing while we're tracing
        source_to_trace(True)
    assert lines_of(loop) <= tracer.lines.keys()
    assert lines_of(source_to_trace) & tracer.lines.keys()
    branches.stop_listening_to_lines()
    assert not local_events()


@needs_monitoring
@pytest.mark.parametrize("stop", [branches.stop_listening_to_lines, branches.uninstall])
def test_equal_code_objects_each_lose_their_events(stop):
    def first():
        return 1

    second = types.FunctionType(first.__code__.replace(), {})
    assert first.__code__ == second.__code__
    assert first.__code__ is not second.__code__
    with Tracer(lines=True):
        first()
        second()
    assert line_events(first.__code__)
    assert line_events(second.__code__)
    stop()
    assert not line_events(first.__code__)
    assert not line_events(second.__code__)


@needs_monitoring
@pytest.mark.skipif(PYPY, reason="no INSTRUCTION events")
def test_other_tools_get_every_instruction_event():
    # CrossHair intercepts calls with these events. It restarts events too, so
    # that it would hear about any which we left behind.
    code = loop.__code__
    monitoring = sys.monitoring
    tool = monitoring.DEBUGGER_ID
    seen = []

    def instructions():
        seen.clear()
        monitoring.restart_events()
        loop(3)
        return list(seen)

    branches.uninstall()
    monitoring.use_tool_id(tool, "test")
    try:
        monitoring.register_callback(
            tool, monitoring.events.INSTRUCTION, lambda _, offset: seen.append(offset)
        )
        monitoring.set_local_events(tool, code, monitoring.events.INSTRUCTION)
        expected = instructions()
        assert expected
        with Tracer(lines=True, all_files=True):
            assert instructions() == expected
        assert instructions() == expected
    finally:
        monitoring.set_local_events(tool, code, 0)
        monitoring.register_callback(tool, monitoring.events.INSTRUCTION, None)
        monitoring.free_tool_id(tool)


@needs_monitoring
def test_inner_tracer_keeps_the_events_which_the_outer_one_wants():
    with Tracer(branches=True) as outer:
        with Tracer(lines=True) as inner:
            loop(10)
        loop(10)
    assert lines_of(loop) <= inner.lines.keys()
    assert within(outer.branches, loop)
    with Tracer(lines=True) as outer:
        with Tracer(branches=True) as inner:
            loop(10)
        source_to_trace(True)
    assert within(inner.branches, loop)
    assert lines_of(loop) <= outer.lines.keys()
    assert lines_of(source_to_trace) & outer.lines.keys()


@needs_monitoring
def test_outer_tracer_keeps_collecting_lines():
    with Tracer(lines=True) as outer:
        with Tracer(lines=True) as inner:
            source_to_trace(True)
        with Tracer(lines=True, branches=True) as both:
            source_to_trace(True)
    assert not inner.lines.keys()
    assert not both.lines.keys()
    assert within(both.branches, source_to_trace)
    first = source_to_trace.__code__.co_firstlineno
    assert (__file__, first + 2) in outer.lines
    branches.uninstall()


@needs_monitoring
@skipif_emscripten
def test_only_one_thread_traces_at_a_time():
    other = Tracer(lines=True, branches=True)

    def trace():
        with other:
            source_to_trace(True)

    with Tracer(branches=True):
        thread = threading.Thread(target=trace)
        thread.start()
        thread.join()
    assert not other.lines.keys()
    assert not other.branches
    # and it didn't disturb the tracer which was running
    assert branches._owner is None
    with other:
        source_to_trace(True)
    assert other.lines.keys()
    branches.uninstall()


@needs_monitoring
def test_callback_survives_another_thread_giving_up_our_tool_id(monkeypatch):
    branches.uninstall()
    monkeypatch.setattr(branches, "_local_branches", True)
    code = source_to_trace.__code__
    assert branches._on_py_start(code, 0) is sys.monitoring.DISABLE


@needs_monitoring
def test_can_give_up_our_tool_id_and_take_it_again():
    with Tracer(branches=True, lines=True):
        pass
    assert sys.monitoring.get_tool(branches.TOOL_ID) == branches.TOOL_NAME
    assert Tracer.can_trace()
    branches.uninstall()
    branches.uninstall()
    assert sys.monitoring.get_tool(branches.TOOL_ID) is None
    assert sys.monitoring.get_events(branches.TOOL_ID) == 0
    assert Tracer.can_trace()
    # code which we had seen before is traced again
    with Tracer(branches=True, lines=True) as tracer:
        source_to_trace(True)
    assert within(tracer.branches, source_to_trace)
    assert tracer.lines.keys()


@needs_monitoring
def test_cannot_trace_if_another_tool_has_our_id():
    branches.uninstall()
    sys.monitoring.use_tool_id(branches.TOOL_ID, "rogue")
    try:
        assert not Tracer.can_trace()
        with Tracer(lines=True, branches=True) as tracer:
            source_to_trace(True)
        assert not tracer.lines.keys()
        assert not tracer.branches
        # and we do nothing to the other tool
        branches.uninstall()
        branches.uninstall()
        assert sys.monitoring.get_tool(branches.TOOL_ID) == "rogue"
    finally:
        sys.monitoring.free_tool_id(branches.TOOL_ID)


def test_cannot_trace_on_pypy_without_monitoring(monkeypatch):
    monkeypatch.setattr(branches, "PYPY", True)
    monkeypatch.setattr(branches, "HAS_MONITORING", False)
    assert not Tracer.can_trace()
    with Tracer(lines=True, branches=True) as tracer:
        source_to_trace(True)
    assert not tracer.lines.keys()
    assert not tracer.branches


@pytest.mark.parametrize(
    "coverage",
    [
        Coverage.NONE,
        Coverage.LINES,
        Coverage.BRANCHES,
        Coverage.LINES | Coverage.BRANCHES,
    ],
)
def test_observations_include_branches_only_on_request(coverage):
    observations = []
    config = ObservabilityConfig(coverage=coverage, callbacks=(observations.append,))

    @given(st.integers())
    @settings(observability=config, database=None, max_examples=5)
    def test(n):
        pass

    test()
    test_cases = [obs for obs in observations if obs.type == "test_case"]
    assert test_cases
    for observation in test_cases:
        collected = observation.metadata.coverage_branches
        if coverage & Coverage.BRANCHES:
            assert isinstance(collected, frozenset)
        else:
            assert collected is None
        if not coverage & Coverage.LINES:
            assert observation.coverage is None
        assert "coverage_branches" not in observation.metadata.to_json()
