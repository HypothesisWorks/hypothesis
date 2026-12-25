# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import dataclasses
from collections import defaultdict
from itertools import accumulate, groupby, pairwise, permutations

import pytest

from hypothesis import HealthCheck, assume, given, settings, strategies as st
from hypothesis.extra.hypofuzz.dashboard.test import Test
from hypothesis.extra.hypofuzz.database import (
    Phase,
    Report,
    StatusCounts,
)
from hypothesis.internal.conjecture.data import Status

from tests.common.debug import find_any

_shared_tests = [(f"database_key_{i}", f"nodeid_{i}") for i in range(10)]


def report_inline(
    *,
    database_key=b"inline-database_key",
    nodeid="inline-nodeid",
    elapsed_time=0.0,
    timestamp=0.0,
    worker_uuid="inline-worker_uuid",
    status_counts=None,
    behaviors=0,
    fingerprints=0,
    since_new_behavior=0,
    phase=Phase.GENERATE,
):
    return Report(
        database_key=database_key,
        nodeid=nodeid,
        elapsed_time=elapsed_time,
        timestamp=timestamp,
        worker_uuid=worker_uuid,
        status_counts=StatusCounts() if status_counts is None else status_counts,
        behaviors=behaviors,
        fingerprints=fingerprints,
        since_new_behavior=since_new_behavior,
        phase=phase,
    )


@st.composite
def worker_reports(draw, *, database_key, nodeid, worker_uuid) -> list[Report]:
    """The reports saved by a single worker, in order.

    elapsed_time, status_counts, behaviors, and fingerprints never decrease.
    timestamp usually tracks elapsed_time, but can jump in either direction if the
    system clock is adjusted, and is relative to an arbitrary (maybe negative) start.
    """
    elapsed_time = 0.0
    clock_offset = 0.0
    status_counts = StatusCounts()
    behaviors = fingerprints = since_new_behavior = 0
    can_fail = draw(st.booleans())

    reports = []
    for ran_test_cases in draw(st.lists(st.booleans())):
        # We also save a report when switching phases, which might be without having
        # run anything since the last report. That is the only way for two reports
        # to have the same elapsed_time, and only their timestamp and phase differ.
        if ran_test_cases:
            elapsed_time += draw(st.floats(0.001, 10_000))
            new_counts = StatusCounts(
                {status: draw(st.integers(0, 1000)) for status in Status}
            )
            if not can_fail:
                new_counts[Status.INTERESTING] = 0
            if not any(new_counts.values()):
                new_counts[Status.VALID] = 1
            status_counts += new_counts

            # a new behavior is always part of a new fingerprint
            new_behaviors = draw(st.integers(0, 10))
            behaviors += new_behaviors
            fingerprints += draw(st.integers(min(new_behaviors, 1), 10))
            if new_behaviors:
                since_new_behavior = 0
            else:
                since_new_behavior += draw(st.integers(0, sum(new_counts.values())))

            if draw(st.integers(0, 9)) == 9:
                clock_offset += draw(st.floats(-10_000, 10_000))
        else:
            # e.g. shrinking takes time, but doesn't count towards elapsed_time.
            # We ignore the unlikely case of the clock going backwards here, since
            # the timestamp is then our only evidence of which report was first.
            clock_offset += draw(st.floats(0, 100))

        reports.append(
            Report(
                database_key=database_key,
                nodeid=nodeid,
                elapsed_time=elapsed_time,
                timestamp=elapsed_time + clock_offset,
                worker_uuid=worker_uuid,
                status_counts=status_counts,
                behaviors=behaviors,
                fingerprints=fingerprints,
                since_new_behavior=(
                    None
                    if status_counts[Status.INTERESTING]
                    or not any(status_counts.values())
                    else since_new_behavior
                ),
                phase=draw(st.sampled_from(Phase)),
            )
        )
    return reports


@st.composite
def reports(
    draw, *, count_workers: int | None = None, overlap: bool = True
) -> list[Report]:
    """Reports for a single test, grouped by worker and in order for each worker.

    If ``overlap=False``, each worker starts after the previous worker has finished.
    """
    database_key, nodeid = draw(st.sampled_from(_shared_tests))
    uuids = draw(
        st.lists(
            st.uuids(version=4).map(str),
            min_size=count_workers or 0,
            max_size=5 if count_workers is None else count_workers,
            unique=True,
        )
    )
    reports = []
    earliest_start = 0.0
    for uuid in uuids:
        worker = draw(
            worker_reports(database_key=database_key, nodeid=nodeid, worker_uuid=uuid)
        )
        if not worker:
            continue
        start = earliest_start + draw(st.floats(1, 10_000))
        offset = start - min(r.timestamp for r in worker)
        worker = [
            dataclasses.replace(r, timestamp=r.timestamp + offset) for r in worker
        ]
        reports += worker
        if not overlap:
            # an upper bound on timestamp_monotonic, which exceeds every timestamp
            # if the clock went backwards.
            earliest_start = max(r.timestamp for r in worker) + worker[-1].elapsed_time
    return reports


def assert_reports_almost_equal(reports1, reports2):
    # like `assert reports1 == reports2`, but handles floating-point errors
    assert len(reports1) == len(reports2)
    for report1, report2 in zip(reports1, reports2, strict=True):
        for attr in set(dataclasses.asdict(report1)) - {
            # (report1 xor report2) might be a ReportWithDiff
            "status_counts_diff",
            "elapsed_time_diff",
            "timestamp_monotonic",
        }:
            v1 = getattr(report1, attr)
            v2 = getattr(report2, attr)
            if attr in ["elapsed_time", "timestamp"]:
                # ignore floating point errors
                assert v1 == pytest.approx(v2), attr
            else:
                assert v1 == v2, attr


def _test_for_reports(reports, *, database_key: bytes = b"", nodeid: str = "") -> Test:
    reports_by_worker = defaultdict(list)
    for report in sorted(reports, key=lambda r: r.elapsed_time):
        reports_by_worker[report.worker_uuid].append(report)
        database_key = report.database_key
        nodeid = report.nodeid

    test = Test(
        database_key=database_key,
        nodeid=nodeid,
        rolling_observations=[],
        corpus_observations=[],
        reports_by_worker=reports_by_worker,
        failures={},
        fatal_failure=None,
    )
    test._check_invariants()
    return test


@given(reports())
def test_reports_strategy_is_monotonic_within_each_worker(reports):
    for _, worker in groupby(reports, key=lambda r: r.worker_uuid):
        for r1, r2 in pairwise(worker):
            assert r1.elapsed_time <= r2.elapsed_time
            assert r1.status_counts <= r2.status_counts
            assert r1.behaviors <= r2.behaviors
            assert r1.fingerprints <= r2.fingerprints
            assert (r1.elapsed_time == r2.elapsed_time) == (
                r1.status_counts == r2.status_counts
            )


@pytest.mark.parametrize(
    "condition",
    [
        pytest.param(
            lambda reports: any(
                r1.worker_uuid == r2.worker_uuid and r1.timestamp > r2.timestamp
                for r1, r2 in pairwise(reports)
            ),
            id="clock-goes-backwards",
        ),
        pytest.param(
            lambda reports: any(
                r1.worker_uuid == r2.worker_uuid and r1.elapsed_time == r2.elapsed_time
                for r1, r2 in pairwise(reports)
            ),
            id="tied-elapsed-time",
        ),
        pytest.param(
            lambda reports: len(
                list(
                    groupby(
                        sorted(reports, key=lambda r: r.timestamp),
                        key=lambda r: r.worker_uuid,
                    )
                )
            )
            > len({r.worker_uuid for r in reports}),
            id="overlapping-workers",
        ),
    ],
)
def test_reports_strategy_can_generate(condition):
    find_any(reports(), condition)


@given(reports(count_workers=1))
def test_single_worker(reports):
    # linearizing reports from a single worker leaves them in order. This includes
    # any Phase.REPLAY reports, because a lone worker never loses coverage.
    test = _test_for_reports(reports)
    assert_reports_almost_equal(test.linear_reports, reports)
    assert test.linear_status_counts() == [r.status_counts for r in reports]
    assert test.linear_elapsed_time() == pytest.approx(
        [r.elapsed_time for r in reports]
    )


@given(reports(overlap=False))
def test_non_overlapping_reports(reports):
    # each worker's reports stay together, in the order that the workers ran
    linear = [
        r for r in _test_for_reports(reports).linear_reports if r.phase != Phase.REPLAY
    ]
    expected = [r for r in reports if r.phase != Phase.REPLAY]
    assert_reports_almost_equal(linear, expected)


@given(st.data())
def test_linearize_decomposes_with_addition(data):
    # test that linearize_reports has the following property:
    #
    #   linearize_reports(reports[:i]) followed by add_report(reports[i:])
    #   is the same for all 0 <= i <= len(reports).
    #
    # (forgive the abuse of notation with add_report).

    reports_ = data.draw(reports(count_workers=1))
    # size = 0 and size = 1 are trivial cases (and more importantly, mess up the
    # nodeid in _test_for_reports, since there are no reports to draw the nodeid
    # from).
    assume(len(reports_) > 1)

    i = data.draw(st.integers(1, len(reports_) - 1))
    test1 = _test_for_reports(reports_)

    test2 = _test_for_reports(reports_[:i])
    for report in reports_[i:]:
        test2.add_report(report)
        test2._check_invariants()

    assert test1.linear_status_counts() == test2.linear_status_counts()
    assert test1.linear_elapsed_time() == pytest.approx(test2.linear_elapsed_time())
    assert_reports_almost_equal(test1.linear_reports, test2.linear_reports)


@given(reports().filter(bool).flatmap(st.permutations))
@settings(suppress_health_check=[HealthCheck.too_slow])
def test_out_of_order_report_invalidates_cache(reports):
    test = _test_for_reports(
        [], database_key=reports[0].database_key, nodeid=reports[0].nodeid
    )
    for report in reports:
        test.add_report(report)
        # the cached values are the same as if we computed them from scratch
        assert test.linear_status_counts() == list(
            accumulate(r.status_counts_diff for r in test.linear_reports)
        )
        assert test.linear_elapsed_time() == list(
            accumulate(r.elapsed_time_diff for r in test.linear_reports)
        )

    test._check_invariants()


def test_out_of_order_report_invalidates_cache_explicit():
    test = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )

    test.add_report(report_inline(elapsed_time=1.0, timestamp=1.0))
    assert test.linear_elapsed_time() == [1.0]

    test.add_report(report_inline(elapsed_time=0.5, timestamp=0.5))
    assert test.linear_elapsed_time() == [0.5, 1.0]

    test.add_report(report_inline(elapsed_time=2.0, timestamp=2.0))
    assert test.linear_elapsed_time() == [0.5, 1.0, 2.0]

    test.add_report(report_inline(elapsed_time=0.75, timestamp=0.75))
    assert test.linear_elapsed_time() == [0.5, 0.75, 1.0, 2.0]

    test.add_report(report_inline(elapsed_time=0.25, timestamp=0.25))
    assert test.linear_elapsed_time() == [0.25, 0.5, 0.75, 1.0, 2.0]

    test._check_invariants()


def test_multiple_workers_no_overlap_explicit():
    # multiple workers but no overlap
    test = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )
    test.add_report(
        report_inline(elapsed_time=1.0, timestamp=101, worker_uuid="worker_1")
    )
    test.add_report(
        report_inline(elapsed_time=5.0, timestamp=105, worker_uuid="worker_1")
    )

    test.add_report(
        report_inline(elapsed_time=1.0, timestamp=201, worker_uuid="worker_2")
    )
    test.add_report(
        report_inline(elapsed_time=5.0, timestamp=205, worker_uuid="worker_2")
    )

    assert test.linear_elapsed_time() == [1.0, 5.0, 6.0, 10.0]


def test_multiple_workers_overlap_explicit():
    # multiple workers, with overlap
    test = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )
    test.add_report(
        report_inline(elapsed_time=1.0, timestamp=101, worker_uuid="worker_1")
    )
    assert test.linear_elapsed_time() == [1.0]
    test.add_report(
        report_inline(elapsed_time=5.0, timestamp=105, worker_uuid="worker_1")
    )
    assert test.linear_elapsed_time() == [1.0, 5.0]

    test.add_report(
        report_inline(elapsed_time=1.0, timestamp=102, worker_uuid="worker_2")
    )
    assert test.linear_elapsed_time() == [1.0, 2.0, 6.0]

    test.add_report(
        report_inline(elapsed_time=5.0, timestamp=106, worker_uuid="worker_2")
    )
    assert test.linear_elapsed_time() == [1.0, 2.0, 6.0, 10.0]


def test_desynced_timestamp():
    # test where the difference in timestamps is different than the difference
    # in elapsed_time between reports, which tests our timestamp_monotonic
    # logic
    test = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )
    test.add_report(
        report_inline(elapsed_time=1.0, timestamp=101, worker_uuid="worker_1")
    )
    test.add_report(
        report_inline(elapsed_time=5.0, timestamp=103, worker_uuid="worker_1")
    )

    test.add_report(
        report_inline(elapsed_time=1.0, timestamp=101.1, worker_uuid="worker_2")
    )
    test.add_report(
        report_inline(elapsed_time=2.0, timestamp=101.5, worker_uuid="worker_2")
    )

    assert test.linear_elapsed_time() == [1.0, 2.0, 3.0, 7.0]
    test._check_invariants()


# ---------------------------------------------------------------------------
# Regression tests for Zac-HD/hypofuzz#244: AssertionError from stale or unsynced linearization
# state when reports arrive across workers with overlapping elapsed_times.
# ---------------------------------------------------------------------------


def _counts(
    *, interesting: int = 0, valid: int = 0, invalid: int = 0, overrun: int = 0
) -> StatusCounts:
    return StatusCounts(
        {
            Status.INTERESTING: interesting,
            Status.VALID: valid,
            Status.INVALID: invalid,
            Status.OVERRUN: overrun,
        }
    )


def test_cache_invalidated_on_middle_insert_from_new_worker():
    # Previously, the cumsum cache was only invalidated if the new report was
    # inserted in the middle of linear_reports AND there was already a later
    # report from the same worker. A new worker's first report landing in the
    # middle fell through the crack and left the cache stale.
    test = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )

    test.add_report(
        report_inline(elapsed_time=1.0, timestamp=101, worker_uuid="worker_1")
    )
    test.add_report(
        report_inline(elapsed_time=5.0, timestamp=105, worker_uuid="worker_1")
    )
    # populate the cache
    assert test.linear_elapsed_time() == [1.0, 5.0]

    # worker_2's first-ever report lands between the two worker_1 entries
    test.add_report(
        report_inline(elapsed_time=1.0, timestamp=102, worker_uuid="worker_2")
    )
    assert test.linear_elapsed_time() == [1.0, 2.0, 6.0]
    test._check_invariants()


def test_all_subsequent_worker_reports_are_recomputed():
    # Previously only the immediately-next report from the worker was rebuilt
    # against the out-of-order insert, leaving the tail with stale diffs.
    test = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )
    for elapsed, ts, valid in [(1.0, 100, 10), (3.0, 102, 30), (4.0, 103, 40)]:
        test.add_report(
            report_inline(
                elapsed_time=elapsed, timestamp=ts, status_counts=_counts(valid=valid)
            )
        )

    # insert out-of-order between the first and second existing reports
    test.add_report(
        report_inline(elapsed_time=2.0, timestamp=101, status_counts=_counts(valid=20))
    )

    reports = test.reports_by_worker["inline-worker_uuid"]
    assert [r.status_counts_diff for r in reports] == [
        _counts(valid=10),
        _counts(valid=10),
        _counts(valid=10),
        _counts(valid=10),
    ]
    test._check_invariants()


def test_recompute_uses_reports_by_worker_not_linear_reports():
    # linear_reports is sorted by timestamp_monotonic; reports_by_worker is
    # sorted by elapsed_time. When finding the next report from a worker to
    # recompute, the search must use reports_by_worker - the two orderings
    # diverge when timestamps and elapsed_times aren't aligned across workers.
    test = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )

    # worker_1: elapsed=1 @ timestamp 200, elapsed=3 @ timestamp 201
    # worker_2: elapsed=2 @ timestamp 100 (sits BEFORE worker_1 in linear_reports)
    test.add_report(
        report_inline(
            elapsed_time=1.0,
            timestamp=200,
            worker_uuid="worker_1",
            status_counts=_counts(valid=10),
        )
    )
    test.add_report(
        report_inline(
            elapsed_time=3.0,
            timestamp=201,
            worker_uuid="worker_1",
            status_counts=_counts(valid=30),
        )
    )
    test.add_report(
        report_inline(
            elapsed_time=2.0,
            timestamp=100,
            worker_uuid="worker_2",
            status_counts=_counts(valid=20),
        )
    )

    # Now insert a worker_1 report at elapsed=2 (between its existing two).
    # The "next" worker_1 report (elapsed=3) comes AFTER worker_2's report in
    # linear_reports; the old search in linear_reports could incorrectly treat
    # worker_2's report as the next one from worker_1 and fail to recompute.
    test.add_report(
        report_inline(
            elapsed_time=2.0,
            timestamp=200.5,
            worker_uuid="worker_1",
            status_counts=_counts(valid=15),
        )
    )

    worker_1_reports = test.reports_by_worker["worker_1"]
    assert [r.status_counts_diff for r in worker_1_reports] == [
        _counts(valid=10),  # 10 - 0
        _counts(valid=5),  # 15 - 10
        _counts(valid=15),  # 30 - 15
    ]
    test._check_invariants()


def test_deterministic_tiebreaker_for_equal_timestamp_monotonic():
    # Two workers submitting reports that land at the same timestamp_monotonic
    # must sort deterministically, so add_report is commutative.
    test_a = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )
    test_b = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )
    reports = [
        report_inline(elapsed_time=1.0, timestamp=100, worker_uuid="worker_a"),
        report_inline(elapsed_time=1.0, timestamp=100, worker_uuid="worker_b"),
    ]
    test_a.add_report(reports[0])
    test_a.add_report(reports[1])
    test_b.add_report(reports[1])
    test_b.add_report(reports[0])

    assert [r.worker_uuid for r in test_a.linear_reports] == [
        r.worker_uuid for r in test_b.linear_reports
    ]
    test_a._check_invariants()
    test_b._check_invariants()


@pytest.mark.parametrize(
    "phases",
    list(permutations([Phase.GENERATE, Phase.SHRINK, Phase.FAILED])),
    ids=lambda phases: "-".join(phase.value for phase in phases),
)
def test_orders_tied_elapsed_time_by_timestamp(phases):
    # Finding a failure saves several reports without advancing elapsed_time. The
    # database might return them in any order, but we show the latest phase.
    timestamps = {Phase.GENERATE: 1.0, Phase.SHRINK: 2.0, Phase.FAILED: 3.0}
    test = _test_for_reports(
        [
            report_inline(elapsed_time=1.0, timestamp=timestamps[phase], phase=phase)
            for phase in phases
        ]
    )
    assert [r.phase for r in test.linear_reports] == list(timestamps)
    assert test.linear_elapsed_time() == [1.0, 1.0, 1.0]


@given(st.data())
@settings(suppress_health_check=[HealthCheck.too_slow], report_multiple_bugs=False)
def test_add_report_is_permutation_invariant(data):
    # The heart of Zac-HD/hypofuzz#244: no matter what order a set of reports arrives in,
    # the linearization should produce the same result. Excluding REPLAY is
    # deliberate - its inclusion in linear_reports depends on the running
    # max behaviors/fingerprints and so is intentionally order-dependent.
    #
    # We also keep only one of any reports from the same worker which are tied on
    # both elapsed_time and timestamp, because nothing says which came first.
    reports_ = list(
        {
            (r.worker_uuid, r.elapsed_time, r.timestamp): r
            for r in data.draw(reports())
            if r.phase is not Phase.REPLAY
        }.values()
    )
    assume(len(reports_) > 1)

    permutation = data.draw(st.permutations(reports_))

    test1 = _test_for_reports(
        [], database_key=reports_[0].database_key, nodeid=reports_[0].nodeid
    )
    for report in reports_:
        test1.add_report(report)

    test2 = _test_for_reports(
        [], database_key=reports_[0].database_key, nodeid=reports_[0].nodeid
    )
    for report in permutation:
        test2.add_report(report)

    assert test1.linear_status_counts() == test2.linear_status_counts()
    assert test1.linear_elapsed_time() == pytest.approx(test2.linear_elapsed_time())
    assert_reports_almost_equal(test1.linear_reports, test2.linear_reports)
    test1._check_invariants()
    test2._check_invariants()


def test_recomputes_replay_reports_which_are_not_linearized():
    test = _test_for_reports(
        [], database_key=b"inline-database_key", nodeid="inline-nodeid"
    )
    test.add_report(report_inline(elapsed_time=2.0, timestamp=2.0, behaviors=5))
    # this found less than we already know about, so we don't linearize it
    test.add_report(report_inline(elapsed_time=3.0, timestamp=3.0, phase=Phase.REPLAY))
    assert test.linear_elapsed_time() == [2.0]

    test.add_report(report_inline(elapsed_time=1.0, timestamp=1.0))
    assert test.linear_elapsed_time() == [1.0, 2.0]
    (reports,) = test.reports_by_worker.values()
    assert [r.elapsed_time_diff for r in reports] == [1.0, 1.0, 1.0]
    test._check_invariants()
