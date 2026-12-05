# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for the hook our pytest plugin uses to implement ``pytest --trace``."""

import time

import pytest

from hypothesis import example, given, settings, strategies as st
from hypothesis.core import debugger_runcall


def recording_runcall(calls):
    def runcall(func, /, *args, **kwargs):
        calls.append((args, kwargs))
        return func(*args, **kwargs)

    return runcall


def test_first_and_final_executions_are_run_under_debugger():
    runcalls = []
    executions = 0

    @settings(database=None)
    @given(st.integers())
    def inner(x):
        nonlocal executions
        executions += 1
        assert x < 10

    with (
        debugger_runcall.with_value(recording_runcall(runcalls)),
        pytest.raises(AssertionError),
    ):
        inner()

    # The first generated example, and then the replay of the minimal failing
    # example, but not any of the other generated or shrinking examples.
    assert len(runcalls) == 2
    assert runcalls[-1] == ((10,), {})
    assert executions > len(runcalls)


def test_explicit_examples_are_run_under_debugger():
    runcalls = []

    @settings(database=None)
    @given(st.integers())
    @example(-1)
    @example(-2)
    def inner(x):
        assert x < 10

    with (
        debugger_runcall.with_value(recording_runcall(runcalls)),
        pytest.raises(AssertionError),
    ):
        inner()

    # The first explicit example is also the first execution, so we don't stop
    # on any generated examples.
    assert runcalls == [((-1,), {}), ((-2,), {}), ((10,), {})]


def test_passing_test_is_run_under_debugger_once():
    runcalls = []

    @given(st.integers())
    def inner(x):
        pass

    with debugger_runcall.with_value(recording_runcall(runcalls)):
        inner()

    assert len(runcalls) == 1


def test_deadline_ignores_time_spent_in_debugger():
    def slow_runcall(func, /, *args, **kwargs):
        if args == (10,):
            # Simulate the user sitting at the debugger prompt
            time.sleep(0.5)
        return func(*args, **kwargs)

    @settings(database=None, deadline=200)
    @given(st.integers())
    def inner(x):
        assert x < 10

    # Not DeadlineExceeded or FlakyFailure
    with debugger_runcall.with_value(slow_runcall), pytest.raises(AssertionError):
        inner()
