# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Exceptions which mean "stop the whole run now" (quitting pdb, pytest.exit())
should propagate immediately, without shrinking, replaying, or saving."""

import bdb

import pytest
from _pytest.outcomes import Exit

from hypothesis import example, given, settings, strategies as st
from hypothesis.control import current_build_context
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.internal.conjecture.engine import ConjectureRunner
from hypothesis.internal.escalation import abort_exceptions_to_reraise

from tests.common.utils import Why, xfail_on_crosshair

ABORT_EXCEPTIONS = pytest.mark.parametrize("exc_type", [bdb.BdbQuit, Exit])


def test_abort_exceptions_are_detected():
    # Both modules are imported by the time we're running under pytest.
    assert set(abort_exceptions_to_reraise()) == {bdb.BdbQuit, Exit}


# Crosshair converts an exception raised while values are still symbolic into
# BackendCannotProceed, which discards the test case; the engine then retries,
# and the retry raises the abort exception for real.  That's one extra call,
# but it's still not shrinking or replaying.
@xfail_on_crosshair(Why.other, strict=False)
@ABORT_EXCEPTIONS
def test_abort_exception_stops_immediately(exc_type):
    db = InMemoryExampleDatabase()
    calls_after_abort = 0
    aborted = False

    @settings(database=db, max_examples=1000)
    @given(st.integers())
    def inner(x):
        nonlocal aborted, calls_after_abort
        if aborted:
            calls_after_abort += 1
        if abs(x) > 10:
            aborted = True
            raise exc_type

    with pytest.raises(exc_type):
        inner()

    assert aborted
    # No shrinking, and no final replay.
    assert calls_after_abort == 0
    # And nothing saved to replay next time.
    assert not any(db.data.values())


@ABORT_EXCEPTIONS
def test_abort_exception_from_explicit_example_is_not_grouped(exc_type):
    @settings(report_multiple_bugs=True, database=None)
    @given(st.integers())
    @example(1)
    @example(2)
    def inner(x):
        if x == 1:
            # Queue up an ordinary failure, which must not hide the abort.
            raise ValueError
        raise exc_type

    with pytest.raises(exc_type):
        inner()


@ABORT_EXCEPTIONS
def test_abort_exception_during_final_replay_is_not_flaky(exc_type):
    @settings(database=None)
    @given(st.integers())
    def inner(x):
        if current_build_context().is_final:
            # e.g. the user hits a breakpoint while we reproduce the minimal
            # failing example, and quits the debugger.
            raise exc_type
        assert abs(x) < 10

    with pytest.raises(exc_type) as excinfo:
        inner()
    # We shouldn't report this as a failing test case, or as flaky.
    assert not getattr(excinfo.value, "__notes__", None)


@ABORT_EXCEPTIONS
def test_engine_does_not_save_abort_exceptions(exc_type):
    def test_function(data):
        data.draw_integer()
        raise exc_type

    db = InMemoryExampleDatabase()
    runner = ConjectureRunner(
        test_function, settings=settings(database=db), database_key=b"key"
    )
    with pytest.raises(exc_type):
        runner.run()
    assert not db.data
