# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import dis
import sys

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis.errors import HypothesisWarning
from hypothesis.internal import branches
from hypothesis.internal.branches import TOOL_ID
from hypothesis.internal.compat import PYPY

from tests.common.utils import skipif_threading

pytestmark = [
    pytest.mark.skipif(sys.version_info[:2] < (3, 12), reason="new namespace"),
]


def listening_to_lines():
    return bool(sys.monitoring.get_events(TOOL_ID) & sys.monitoring.events.LINE)


def test_monitoring_warns_on_registered_tool_id(warns_or_raises):
    # we can't trace if something else has registered our tool id.
    branches.uninstall()
    sys.monitoring.use_tool_id(TOOL_ID, "rogue")
    try:
        with warns_or_raises(HypothesisWarning, match=r"already taken by tool rogue"):

            @given(st.integers())
            def f(n):
                raise AssertionError

            with pytest.raises(AssertionError):
                f()
    finally:
        sys.monitoring.free_tool_id(TOOL_ID)


@skipif_threading
def test_never_listens_to_the_lines_of_all_code(monkeypatch):
    branches.uninstall()
    registered = []
    use_tool_id = sys.monitoring.use_tool_id

    def counting_use_tool_id(tool_id, name):
        registered.append(tool_id)
        use_tool_id(tool_id, name)

    monkeypatch.setattr(sys.monitoring, "use_tool_id", counting_use_tool_id)
    listening = set()

    # no database, so that the failure is found and shrunk rather than replayed
    @settings(database=None)
    @given(st.lists(st.integers()))
    def f(xs):
        listening.add(listening_to_lines())
        assert sum(xs) < 100

    with pytest.raises(AssertionError):
        f()

    # explaining the failure only needs events from the code which it runs
    assert listening == {False}
    # under one registration, which we keep
    assert registered == [TOOL_ID]
    assert sys.monitoring.get_tool(TOOL_ID) == branches.TOOL_NAME


def make_target():
    def target(x):
        return abs(
            x,
        )

    return target


def instruction_events_at_the_call(function):
    """Run function once, and count another tool's INSTRUCTION events at its call.

    A LINE callback which returns ``DISABLE`` makes CPython 3.12 and 3.13 skip
    other tools' INSTRUCTION events at the same instruction (gh-5055).
    """
    monitoring = sys.monitoring
    tool = monitoring.DEBUGGER_ID
    if monitoring.get_tool(tool) is not None:
        pytest.skip("the debugger's tool id is already taken")
    code = function.__code__
    call = next(i.offset for i in dis.get_instructions(code) if i.opname == "CALL")
    heard = []

    def on_instruction(seen, offset):
        if seen is code and offset == call:
            heard.append(offset)

    monitoring.use_tool_id(tool, "test")
    try:
        monitoring.register_callback(
            tool, monitoring.events.INSTRUCTION, on_instruction
        )
        monitoring.set_local_events(tool, code, monitoring.events.INSTRUCTION)
        function(1)
    finally:
        monitoring.set_local_events(tool, code, 0)
        monitoring.register_callback(tool, monitoring.events.INSTRUCTION, None)
        monitoring.free_tool_id(tool)
    return len(heard)


@skipif_threading
@pytest.mark.skipif(
    PYPY, reason="PyPy does not skip INSTRUCTION events for disabled LINE events"
)
def test_other_tools_hear_instructions_after_explaining_a_failure():
    # gh-5055: we take our line events off the code objects which have them when
    # the last tracer which wanted lines exits, so that another tool which
    # watches instructions still hears about them after a failing test.
    branches.uninstall()
    assert instruction_events_at_the_call(make_target()) == 1

    @settings(database=None)
    @given(st.integers())
    def f(x):
        assert x < 5

    with pytest.raises(AssertionError):
        f()

    # a function which has never run before, so which Hypothesis would have
    # given line events as it started
    target = make_target()
    assert not sys.monitoring.get_local_events(TOOL_ID, target.__code__) & (
        sys.monitoring.events.LINE
    )
    assert instruction_events_at_the_call(target) == 1
