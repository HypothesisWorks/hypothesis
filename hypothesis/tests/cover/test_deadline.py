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
import re
import signal
import subprocess
import sys
import time

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis.errors import DeadlineExceeded, FlakyFailure, InvalidArgument
from hypothesis.internal.compat import PYPY
from hypothesis.internal.conjecture import junkdrawer
from hypothesis.internal.conjecture.junkdrawer import (
    gc_cumulative_time,
    remove_gc_callback,
)

from tests.common.utils import assert_failing_output, fails_with

pytestmark = pytest.mark.skipif(
    settings.get_current_profile_name() == "threading",
    reason="takes a long time because we don't monkeypatch time",
)


def test_raises_deadline_on_slow_test():
    @settings(deadline=500)
    @given(st.integers())
    def slow(i):
        time.sleep(1)

    with pytest.raises(DeadlineExceeded):
        slow()


@pytest.mark.skipif(
    settings().deadline is None,
    reason="not expected to fail if deadline is disabled",
)
@fails_with(DeadlineExceeded)
@given(st.integers())
def test_slow_tests_are_errors_by_default(i):
    time.sleep(1)


def test_non_numeric_deadline_is_an_error():
    with pytest.raises(InvalidArgument):
        settings(deadline="3 seconds")


@given(st.integers())
@settings(deadline=None)
def test_slow_with_none_deadline(i):
    time.sleep(1)


def test_raises_flaky_if_a_test_becomes_fast_on_rerun():
    once = True

    @settings(deadline=500, backend="hypothesis")
    @given(st.integers())
    def test_flaky_slow(i):
        nonlocal once
        if once:
            once = False
            time.sleep(1)

    with pytest.raises(FlakyFailure):
        test_flaky_slow()


def test_deadlines_participate_in_shrinking():
    @settings(deadline=500, max_examples=1000, database=None)
    @given(st.integers(min_value=0))
    def slow_if_large(i):
        if i >= 1000:
            time.sleep(1)

    assert_failing_output(
        slow_if_large,
        expected_exception=DeadlineExceeded,
        i=1000,
    )


def test_keeps_you_well_above_the_deadline():
    seen = set()
    failed_once = False

    @settings(deadline=100, backend="hypothesis")
    @given(st.integers(0, 2000))
    def slow(i):
        nonlocal failed_once
        # Make sure our initial failure isn't something that immediately goes flaky.
        if not failed_once:
            if i * 0.9 <= 100:
                return
            else:
                failed_once = True

        t = i / 1000
        if i in seen:
            time.sleep(0.9 * t)
        else:
            seen.add(i)
            time.sleep(t)

    with pytest.raises(DeadlineExceeded):
        slow()


def test_gives_a_deadline_specific_flaky_error_message():
    once = True

    @settings(deadline=100, backend="hypothesis")
    @given(st.integers())
    def slow_once(i):
        nonlocal once
        if once:
            once = False
            time.sleep(0.2)

    with pytest.raises(FlakyFailure) as err:
        slow_once()
    assert "Unreliable test timing" in "\n".join(err.value.__notes__)
    # this used to be "took 2", but we saw that flake (on pypy, though unsure if
    # that means anything) with "took 199.59ms". It's possible our gc accounting
    # is incorrect, or we could just be running into rare non-guarantees of
    # time.sleep.
    assert re.search(r"took \d", "\n".join(err.value.__notes__))


@pytest.mark.parametrize("slow_strategy", [False, True])
@pytest.mark.parametrize("slow_test", [False, True])
def test_should_only_fail_a_deadline_if_the_test_is_slow(slow_strategy, slow_test):
    s = st.integers()
    if slow_strategy:
        s = s.map(lambda x: time.sleep(0.08))

    @settings(deadline=50)
    @given(st.data())
    def test(data):
        data.draw(s)
        if slow_test:
            time.sleep(0.1)

    if slow_test:
        with pytest.raises(DeadlineExceeded):
            test()
    else:
        test()


@pytest.mark.skipif(
    PYPY or not hasattr(gc, "callbacks"), reason="CPython specific gc delay"
)
def test_should_not_fail_deadline_due_to_gc():
    @settings(max_examples=1, deadline=50)
    @given(st.integers())
    def test(i):
        before = time.perf_counter()
        gc.collect()
        assert time.perf_counter() - before >= 0.1  # verify that we're slow

    def delay(phase, _info):
        if phase == "start":
            time.sleep(0.1)

    try:
        gc.callbacks.append(delay)
        test()
    finally:
        gc.callbacks.remove(delay)


@pytest.mark.skipif(
    PYPY or not hasattr(gc, "callbacks"), reason="CPython specific gc callback"
)
def test_remove_gc_callback():
    def dummy(phase, info):
        pass

    gc.callbacks.append(dummy)
    remove_gc_callback(dummy)
    assert dummy not in gc.callbacks
    # Calling again when already removed is a no-op.
    remove_gc_callback(dummy)


@pytest.mark.skipif(
    not (hasattr(gc, "hooks") or hasattr(gc, "callbacks")),
    reason="can't tell when gc runs",
)
def test_measures_time_spent_in_gc(monkeypatch):
    # our fake clock replaces these while running tests, so add them again
    monkeypatch.setattr(junkdrawer, "_gc_initialized", False)
    before = gc_cumulative_time()
    try:
        gc.collect()
        assert gc_cumulative_time() > before
    finally:
        if hasattr(gc, "callbacks"):
            remove_gc_callback(junkdrawer.gc_callback)


INTERRUPT_DURING_GC = """
import gc
import signal
import time

from hypothesis.internal.branches import Tracer
from hypothesis.internal.conjecture.junkdrawer import gc_cumulative_time

gc_cumulative_time()
tracer = Tracer(branches=True, lines=True)
callbacks = len(gc.callbacks)
tracer.__enter__()
assert len(gc.callbacks) == callbacks + 2
signal.signal(signal.SIGALRM, signal.default_int_handler)
garbage = []
for _ in range(100_000):
    garbage.append([])
    garbage[-1].append(garbage[-1])

for _ in range(5):
    deadline = time.monotonic() + 10
    try:
        signal.setitimer(signal.ITIMER_REAL, 0.01)
        while time.monotonic() < deadline:
            gc.collect()
    except KeyboardInterrupt:
        continue
    raise AssertionError("lost a KeyboardInterrupt")
"""


@pytest.mark.skipif(not hasattr(signal, "setitimer"), reason="no signals on Windows")
@pytest.mark.skipif(PYPY, reason="PyPy itself can lose these")
def test_does_not_lose_interrupts_during_gc():
    subprocess.run([sys.executable, "-c", INTERRUPT_DURING_GC], check=True)
