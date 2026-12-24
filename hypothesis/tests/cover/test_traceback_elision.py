# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import traceback

import pytest

from hypothesis import Verbosity, given, settings, strategies as st
from hypothesis.internal.escalation import current_pytest_item


@pytest.mark.parametrize("verbosity", [Verbosity.normal, Verbosity.debug])
@pytest.mark.parametrize("env_value", ["", "1"])
def test_tracebacks_omit_hypothesis_internals(monkeypatch, env_value, verbosity):
    monkeypatch.setenv("HYPOTHESIS_NO_TRACEBACK_TRIM", env_value)

    @settings(verbosity=verbosity)
    @given(st.just(False))
    def simplest_failure(x):
        raise ValueError

    try:
        simplest_failure()
    except ValueError as e:
        tb = traceback.extract_tb(e.__traceback__)
        # Unless in debug mode, Hypothesis adds 1 frame - the least possible!
        # (4 frames: this one, simplest_failure, internal frame, assert False)
        if verbosity < Verbosity.debug and not env_value:
            assert len(tb) == 4
        else:
            assert len(tb) >= 5


@pytest.mark.parametrize("usepdb", [False, True])
def test_exception_group_traceback_under_pytest_pdb(request, monkeypatch, usepdb):
    monkeypatch.setattr(request.node.config.option, "usepdb", usepdb)

    @settings(database=None, report_multiple_bugs=True, backend="hypothesis")
    @given(st.integers())
    def multi_failure(x):
        if x > 100:
            raise ValueError("big")
        if x < -100:
            raise TypeError("small")

    with (
        current_pytest_item.with_value(request.node),
        pytest.raises(ExceptionGroup) as exc_info,
    ):
        multi_failure()

    frames = traceback.extract_tb(exc_info.value.__traceback__)
    if usepdb:
        assert frames[-1].name == "multi_failure"
        assert frames[-1].line in (
            'raise ValueError("big")',
            'raise TypeError("small")',
        )
    else:
        assert frames[-1].name == "wrapped_test"


def test_user_exception_group_traceback_under_pytest_pdb(request, monkeypatch):
    monkeypatch.setattr(request.node.config.option, "usepdb", True)

    @settings(database=None)
    @given(st.just(1))
    def raises_group(x):
        raise ExceptionGroup("user group", [ValueError("unraised leaf")])

    with (
        current_pytest_item.with_value(request.node),
        pytest.raises(ExceptionGroup) as exc_info,
    ):
        raises_group()

    frames = traceback.extract_tb(exc_info.value.__traceback__)
    assert frames[-1].name == "raises_group"
    assert 'raise ExceptionGroup("user group"' in (frames[-1].line or "")
