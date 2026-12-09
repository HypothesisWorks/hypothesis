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
import threading
from contextlib import contextmanager

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis.errors import HypothesisWarning
from hypothesis.internal import scrutineer
from hypothesis.internal.compat import PYPY
from hypothesis.internal.scrutineer import (
    MONITORING_TOOL_ID,
    Tracer,
    monitoring_session,
)

from tests.common.utils import skipif_emscripten, skipif_threading


@contextmanager
def using_tool_id(tool_id, tool_name):
    try:
        sys.monitoring.use_tool_id(tool_id, tool_name)
        yield
    finally:
        sys.monitoring.free_tool_id(tool_id)


@pytest.mark.skipif(sys.version_info[:2] < (3, 12), reason="new namespace")
@pytest.mark.skipif(PYPY, reason="scrutineer is disabled on PyPy")
def test_monitoring_warns_on_registered_tool_id(warns_or_raises):

    # scrutineer can't run if something has already registered its tool id.
    with (
        using_tool_id(MONITORING_TOOL_ID, "rogue"),
        warns_or_raises(HypothesisWarning, match=r"already taken by tool rogue"),
    ):

        @given(st.integers())
        def f(n):
            raise AssertionError

        with pytest.raises(AssertionError):
            f()


@pytest.mark.skipif(sys.version_info[:2] < (3, 12), reason="new namespace")
@pytest.mark.skipif(PYPY, reason="scrutineer is disabled on PyPy")
def test_tracer_clears_monitoring_state_on_exit():
    if sys.monitoring.get_tool(MONITORING_TOOL_ID) is not None:
        pytest.skip("monitoring tool id is already in use")

    with Tracer(should_trace=True):
        assert sys.monitoring.get_events(MONITORING_TOOL_ID) != 0

    assert sys.monitoring.get_tool(MONITORING_TOOL_ID) is None
    assert sys.monitoring.get_events(MONITORING_TOOL_ID) == 0
    for event in scrutineer.MONITORING_EVENTS:
        assert sys.monitoring.register_callback(MONITORING_TOOL_ID, event, None) is None


def assert_monitoring_released():
    assert sys.monitoring.get_tool(MONITORING_TOOL_ID) is None
    assert sys.monitoring.get_events(MONITORING_TOOL_ID) == 0


@skipif_threading
@pytest.mark.skipif(sys.version_info[:2] < (3, 12), reason="new namespace")
@pytest.mark.skipif(PYPY, reason="scrutineer is disabled on PyPy")
def test_monitoring_is_registered_once_per_run(monkeypatch):
    if sys.monitoring.get_tool(MONITORING_TOOL_ID) is not None:
        pytest.skip("monitoring tool id is already in use")

    calls = []
    use_tool_id = sys.monitoring.use_tool_id

    def counting_use_tool_id(tool_id, name):
        calls.append(tool_id)
        use_tool_id(tool_id, name)

    monkeypatch.setattr(sys.monitoring, "use_tool_id", counting_use_tool_id)

    # no database, so that the failure is found and shrunk rather than replayed
    @settings(database=None)
    @given(st.lists(st.integers()))
    def f(xs):
        assert sum(xs) < 100

    with pytest.raises(AssertionError):
        f()

    # many test cases were traced while shrinking, but with one registration
    assert calls == [MONITORING_TOOL_ID]
    assert_monitoring_released()


@skipif_threading
@pytest.mark.skipif(sys.version_info[:2] < (3, 12), reason="new namespace")
@pytest.mark.skipif(PYPY, reason="scrutineer is disabled on PyPy")
def test_monitoring_session_shares_registration_between_tracers():
    if sys.monitoring.get_tool(MONITORING_TOOL_ID) is not None:
        pytest.skip("monitoring tool id is already in use")

    def traced_lines():
        x = 1
        return x + 1

    with monitoring_session():
        # registration is deferred until something is traced
        assert sys.monitoring.get_tool(MONITORING_TOOL_ID) is None
        with monitoring_session():  # nested sessions share the outer one
            for _ in range(2):
                with Tracer(should_trace=True) as tracer:
                    traced_lines()
                    # a nested tracer must not take over the active one
                    assert not Tracer.can_trace()
                assert tracer.branches
                assert Tracer.can_trace()
                assert sys.monitoring.get_tool(MONITORING_TOOL_ID) == "scrutineer"

    assert_monitoring_released()


@skipif_threading
@skipif_emscripten
@pytest.mark.skipif(sys.version_info[:2] < (3, 12), reason="new namespace")
@pytest.mark.skipif(PYPY, reason="scrutineer is disabled on PyPy")
def test_monitoring_session_belongs_to_its_thread():
    if sys.monitoring.get_tool(MONITORING_TOOL_ID) is not None:
        pytest.skip("monitoring tool id is already in use")

    with monitoring_session():
        with Tracer(should_trace=True):
            pass

        # other threads see the tool id as taken, and can't attach to the session
        other = []
        thread = threading.Thread(target=lambda: other.append(Tracer.can_trace()))
        thread.start()
        thread.join()
        assert other == [False]

    assert_monitoring_released()
