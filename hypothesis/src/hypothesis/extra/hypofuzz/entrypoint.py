# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Runs the fuzzer and dashboard, for the ``hypothesis fuzz`` command."""

import os
import sys
from multiprocessing import Process
from typing import NoReturn

import click
import psutil

from hypothesis.extra.hypofuzz import detection


def run_fuzzer(
    *,
    numprocesses: int | None,
    dashboard: bool,
    dashboard_only: bool,
    host: str,
    port: int,
    pytest_args: tuple[str, ...],
) -> NoReturn:
    """Implements the ``hypothesis fuzz`` command, which is defined in
    hypothesis.extra.cli so that it exists without our dependencies."""
    if numprocesses is None:
        # we match the -n auto behaviour of pytest-xdist by default
        numprocesses = psutil.cpu_count(logical=False) or psutil.cpu_count() or 1

    detection._in_hypofuzz_run = True

    dash_proc = None
    if dashboard or dashboard_only:
        from hypothesis.extra.hypofuzz.dashboard.dashboard import (
            start_dashboard_process,
        )

        dash_proc = Process(
            target=start_dashboard_process,
            kwargs={
                "host": host,
                "port": port,
                "pytest_args": pytest_args,
                "print_status": dashboard_only,
            },
        )
        dash_proc.start()

        if dashboard_only:
            dash_proc.join()
            sys.exit(1)

    try:
        _fuzz_impl(
            n_processes=numprocesses,
            pytest_args=pytest_args,
        )
    except BaseException:
        if dash_proc:
            dash_proc.kill()
        raise
    finally:
        if dash_proc:
            dash_proc.join()
    sys.exit(1)
    raise NotImplementedError("unreachable")


def _debug_ranges_disabled() -> bool:
    return (
        # -X no_debug_ranges. sys._xoptions is only present on cpython
        (hasattr(sys, "_xoptions") and "no_debug_ranges" in sys._xoptions)
        or os.environ.get("PYTHONNODEBUGRANGES") is not None
        or any(
            v is None
            # only checked on 3.12+
            for v in _debug_ranges_disabled.__code__.co_positions()
        )
    )


def _fuzz_impl(n_processes: int, pytest_args: tuple[str, ...]) -> None:
    from hypothesis.extra.hypofuzz.hypofuzz import FuzzWorkerHub

    if sys.version_info[:2] >= (3, 12) and _debug_ranges_disabled():
        raise Exception(
            "The current python interpreter lacks position information for its "
            "code, which Hypothesis relies on to track branch coverage.\n\nThis can "
            "happen if you passed -X no_debug_ranges or set the PYTHONNODEBUGRANGES "
            "environment variable before running python."
        )

    from hypothesis.extra.hypofuzz.collection import collect_tests

    # With our arguments validated, it's time to actually do the work.
    print("collecting tests... ", end="", flush=True)
    collection = collect_tests(pytest_args)
    print("done")
    tests = collection.fuzz_targets
    if not tests:
        raise click.UsageError(
            f"No property-based tests were collected. pytest args: {pytest_args}"
        )

    skipped_s = "s" * (len(collection.not_collected) != 1)
    skipped_msg = (
        ""
        if not collection.not_collected
        else f" (skipped {len(collection.not_collected)} test{skipped_s})"
    )
    n_s = "es" * (n_processes != 1)
    tests_s = "s" * (len(tests) != 1)
    print(
        f"using {n_processes} process{n_s} to fuzz {len(tests)} "
        f"test{tests_s}{skipped_msg}"
    )

    hub = FuzzWorkerHub(
        nodeids=[t.nodeid for t in tests],
        pytest_args=pytest_args,
        n_processes=n_processes,
    )
    hub.start()

    print("Found a failing input for every test!", file=sys.stderr)
