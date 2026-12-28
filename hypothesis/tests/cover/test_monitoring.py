# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import sys

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis.errors import HypothesisWarning
from hypothesis.internal import branches
from hypothesis.internal.branches import TOOL_ID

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


@skipif_threading
def test_stops_listening_to_lines_when_the_run_ends():
    def line_events():
        return sys.monitoring.get_local_events(TOOL_ID, target.__code__)

    def target(x):
        listening.add(line_events())
        return x

    listening = set()

    @settings(database=None)
    @given(st.integers())
    def f(x):
        assert target(x) < 5

    with pytest.raises(AssertionError):
        f()

    assert sys.monitoring.events.LINE in listening
    assert not line_events()
    # nor do we start again, if another tool restarts our events
    sys.monitoring.restart_events()
    target(1)
    assert not line_events()
