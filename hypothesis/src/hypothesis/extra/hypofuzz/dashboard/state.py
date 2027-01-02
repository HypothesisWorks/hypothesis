# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""The state behind the dashboard, kept up to date from database events."""

import traceback
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal

from hypothesis import settings
from hypothesis.database import ListenerEventT
from hypothesis.extra.hypofuzz.collection import CollectionResult, collect_tests
from hypothesis.extra.hypofuzz.dashboard.models import (
    AddFailuresEvent,
    AddObservationsEvent,
    AddReportsEvent,
    DashboardEventT,
    DashboardFailure,
    RemoveCorpusObservationsEvent,
    SetFailuresEvent,
    SetFatalFailureEvent,
    dashboard_failures,
    dashboard_fatal_failure,
    dashboard_observation,
    dashboard_report,
)
from hypothesis.extra.hypofuzz.dashboard.patching import (
    add_patch,
    discard_examples,
)
from hypothesis.extra.hypofuzz.dashboard.test import Test
from hypothesis.extra.hypofuzz.database import (
    DatabaseEvent,
    DatabaseEventKey,
    FailureState,
    FatalFailure,
    HypofuzzDatabase,
    KnownKeys,
    Observation,
    ObservationStatus,
    Report,
    choices_hash,
    convert_db_key,
)
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget

# keep in sync with dashboard.ts
SKIP_EXCEPTIONS = ("Skipped", "SkipTest")

# nodeid: Test
TESTS: dict[str, "Test"] = {}
# The nodeids of tests for which we've loaded the observations too. We do that last,
# because the overview doesn't need them.
OBSERVATIONS_LOADED: set[str] = set()
# {nodeid: events}, for whatever changes before we've loaded what it would change.
_DEFERRED: dict[str, list[DatabaseEvent]] = defaultdict(list)
OBSERVATION_KEYS = (
    DatabaseEventKey.ROLLING_OBSERVATION,
    DatabaseEventKey.CORPUS_OBSERVATION,
)
COLLECTION_RESULT: CollectionResult | None = None
db: HypofuzzDatabase | None = None
# This only matters for the versions of a test from before we started, so we only read it
# from the database once, when someone first looks at a test.
KNOWN_KEYS: KnownKeys | None = None
# False if we might be somewhere without threads, see inprocess.py
USE_THREADS: bool = True
# how many other versions of each test to show
MAX_VERSIONS = 10


def collect(pytest_args: Sequence[str]) -> None:
    """Collect the tests to show, and find the database which their workers use."""
    global COLLECTION_RESULT
    global db

    # we run a pytest collection step for the dashboard to pick up on the database
    # from any custom profiles, and as a ground truth for what tests to display.
    COLLECTION_RESULT = collect_tests(pytest_args)
    database = settings().database
    assert database is not None
    db = HypofuzzDatabase(database)


def _add_patch(
    nodeid: str,
    observation: Observation,
    observation_type: Literal["covering", "failing"],
) -> None:
    assert COLLECTION_RESULT is not None
    if observation_type == "failing" and any(
        f"{name} at" in observation.status_reason for name in SKIP_EXCEPTIONS
    ):
        # we record skipping a test like a failure, but there's nothing to reproduce
        return
    target = [
        target for target in COLLECTION_RESULT.fuzz_targets if target.nodeid == nodeid
    ]
    assert len(target) == 1
    add_patch(
        test_function=target[0].wrapped_test,
        nodeid=nodeid,
        observation=observation,
        observation_type=observation_type,
    )


def _targets(database_key: bytes) -> list[str]:
    """The nodeids of each test with this key. There's usually only one, but tests with
    identical source code share a key, even if they're in different files."""
    assert COLLECTION_RESULT is not None
    return [
        target.nodeid
        for target in COLLECTION_RESULT.fuzz_targets
        if target.database_key == database_key
    ]


def _shown_by(
    nodeid: str, database_key: bytes, *, known_keys: KnownKeys | None = None
) -> Callable[[str], bool]:
    """Whether the test ``nodeid`` should show what was saved under its key for some
    other nodeid, which might be the same one.

    If a test is moved or renamed without changing its key, it takes over what was saved
    for the old nodeid. Otherwise, we only show what each test found for itself.

    If no test has this key any more, then pass ``known_keys`` to find those which did.
    """
    assert COLLECTION_RESULT is not None
    exists = {target.nodeid for target in COLLECTION_RESULT.fuzz_targets}
    exists |= COLLECTION_RESULT.not_collected.keys()
    candidates = _targets(database_key)
    if not candidates and known_keys is not None:
        candidates = [n for n in known_keys.nodeids(database_key) if n in exists]
    adopts = candidates[:1] == [nodeid]

    def is_shown(saved_nodeid: str) -> bool:
        return saved_nodeid == nodeid or (adopts and saved_nodeid not in exists)

    return is_shown


def _is_same_run(
    report: Report, reports_by_worker: Mapping[str, Sequence[Report]]
) -> bool:
    """We never mix reports for different nodeids from a single worker, because each
    has its own running totals."""
    existing = reports_by_worker.get(report.worker_uuid)
    return not existing or existing[0].nodeid == report.nodeid


def dashboard_events(db_event: DatabaseEvent) -> list[DashboardEventT]:
    """Update every test with the key of this event, and return the changes."""
    events = [
        _update_test(nodeid, db_event) for nodeid in _targets(db_event.database_key)
    ]
    return [event for event in events if event is not None]


def _update_test(nodeid: str, db_event: DatabaseEvent) -> DashboardEventT | None:
    if nodeid not in TESTS or (
        db_event.key in OBSERVATION_KEYS and nodeid not in OBSERVATIONS_LOADED
    ):
        # we might or might not have already read this from the database
        _DEFERRED[nodeid].append(db_event)
        return None
    return dashboard_event(TESTS[nodeid], db_event)


def _handle_deferred(nodeid: str) -> None:
    # We haven't shown anyone what these would change, so there's nothing to tell them.
    for db_event in _DEFERRED.pop(nodeid, []):
        try:
            _update_test(nodeid, db_event)
        except Exception:
            # we'll find this when we next refresh
            traceback.print_exc()


def dashboard_event(test: Test, db_event: DatabaseEvent) -> DashboardEventT | None:
    nodeid = test.nodeid
    is_shown = _shown_by(nodeid, test.database_key_bytes)
    event: DashboardEventT | None = None
    if db_event.type == "save":
        value = db_event.value
        assert value is not None

        if db_event.key is DatabaseEventKey.REPORT:
            assert isinstance(value, Report)
            if (
                not is_shown(value.nodeid)
                or test.has_report(value)
                or not _is_same_run(value, test.reports_by_worker)
            ):
                return None

            test.add_report(value)
            event = AddReportsEvent(
                nodeid=nodeid,
                worker_uuid=value.worker_uuid,
                reports=[dashboard_report(value)],
                stability=test.stability,
            )
        elif db_event.key in [
            DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION,
            DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION,
        ]:
            assert isinstance(value, Observation)
            if not is_shown(value.property):
                return None
            state = (
                FailureState.UNSHRUNK
                if db_event.key is DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION
                else FailureState.SHRUNK
            )
            event = AddFailuresEvent(
                nodeid=nodeid,
                failures={
                    value.status_reason: DashboardFailure(
                        state=state, observation=dashboard_observation(value)
                    )
                },
            )
            test.failures[value.status_reason] = (state, value)
            _add_patch(nodeid, value, "failing")
        elif db_event.key is DatabaseEventKey.ROLLING_OBSERVATION:
            assert isinstance(value, Observation)
            observations = test.rolling_observations
            if value in observations or not is_shown(value.property):
                return None
            # TODO store rolling_observationas as a proper logn sortedlist,
            # probably requires refactoring Test to be a proper class (not a
            # dataclass)
            observations.append(value)
            observations.sort(key=lambda o: -o.run_start)
            test.rolling_observations = observations[:300]
            event = AddObservationsEvent(
                nodeid=nodeid,
                observation_type="rolling",
                observations=[dashboard_observation(value)],
            )
        elif db_event.key is DatabaseEventKey.CORPUS_OBSERVATION:
            assert isinstance(value, Observation)
            assert db_event.choices_hash is not None
            corpus_observations = test.corpus_observations
            existing = corpus_observations.get(db_event.choices_hash, [])
            if value in existing or not is_shown(value.property):
                return None
            corpus_observations[db_event.choices_hash] = [*existing, value]
            _add_patch(nodeid, value, "covering")
            event = AddObservationsEvent(
                nodeid=nodeid,
                observation_type="corpus",
                observations=[dashboard_observation(value)],
            )
        elif db_event.key is DatabaseEventKey.FAILURE_FATAL:
            assert isinstance(value, FatalFailure)
            if not is_shown(value.nodeid):
                return None
            test.fatal_failure = value
            event = SetFatalFailureEvent(
                nodeid=nodeid,
                fatal_failure=dashboard_fatal_failure(value),
            )
        else:
            return None
    elif db_event.type == "delete":
        if db_event.key in [
            DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION,
            DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION,
        ]:
            if (value := db_event.value) is not None:
                state = (
                    FailureState.UNSHRUNK
                    if db_event.key is DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION
                    else FailureState.SHRUNK
                )
                if test.failures.get(value.status_reason) != (state, value):
                    # we're showing something else for this failure, usually
                    # because it was shrunk
                    return None
            # Either we don't know which failure was deleted, because the database
            # doesn't support value deletion, or it's one that we were showing and
            # there might be another example of the same error. Re-scan them.
            failure_observations = get_failures(nodeid, db_event.database_key)
            test.failures = failure_observations
            discard_examples(nodeid, "failing", keep=failure_observations)
            event = SetFailuresEvent(
                nodeid=nodeid, failures=dashboard_failures(failure_observations)
            )
        elif db_event.key is DatabaseEventKey.FAILURE_FATAL:
            if db_event.value not in (None, test.fatal_failure):
                return None
            test.fatal_failure = None
            event = SetFatalFailureEvent(
                nodeid=nodeid,
                fatal_failure=None,
            )
        elif db_event.key is DatabaseEventKey.CORPUS_OBSERVATION:
            assert db_event.choices_hash is not None
            existing = test.corpus_observations.get(db_event.choices_hash, [])
            if db_event.value is None:
                assert db is not None
                in_database = list(
                    db.corpus_observations.fetch_all_by_hash(
                        db_event.database_key, db_event.choices_hash
                    )
                )
                removed = [o for o in existing if o not in in_database]
            else:
                removed = [o for o in existing if o == db_event.value]
            if not removed:
                return None

            if remaining := [o for o in existing if o not in removed]:
                test.corpus_observations[db_event.choices_hash] = remaining
            else:
                del test.corpus_observations[db_event.choices_hash]
            discard_examples(
                nodeid,
                "covering",
                keep={o.representation for o in test.all_corpus_observations},
            )
            event = RemoveCorpusObservationsEvent(
                nodeid=nodeid,
                observations=[dashboard_observation(o) for o in removed],
            )
        else:
            return None
    else:
        raise ValueError(f"Unknown database event type: {db_event.type}")

    return event


def handle_listener_event(listener_event: ListenerEventT) -> list[DashboardEventT]:
    """Update our state for this database event, and return events describing
    the changes to the frontend, if there is anything to tell it."""
    db_event = DatabaseEvent.from_event(listener_event)
    # In the single-command ``hypothesis fuzz`` case, this is a
    # transmission from a worker launched by that command to the
    # dashboard launched by that command. The schemas should never
    # be mismatched in this case.
    #
    # However, in the distributed case, a worker might be running an old
    # hypofuzz version while the dashboard runs a newer version. Here,
    # a None report from a parse error could occur.
    if db_event is None:
        return []

    return dashboard_events(db_event)


def missed_events(test: Test) -> list[DatabaseEvent]:
    """Events for whatever is in the database but not in our state. The database
    doesn't promise to tell us about every change."""
    assert db is not None
    database_key = test.database_key_bytes
    is_shown = _shown_by(test.nodeid, database_key)
    events: list[DatabaseEvent] = []

    def add(key: DatabaseEventKey, value: Any, **kwargs: Any) -> None:
        events.append(
            DatabaseEvent(
                type="save", database_key=database_key, key=key, value=value, **kwargs
            )
        )

    for report in sorted(db.reports.fetch(database_key), key=lambda r: r.elapsed_time):
        if (
            is_shown(report.nodeid)
            and not test.has_report(report)
            and _is_same_run(report, test.reports_by_worker)
        ):
            add(DatabaseEventKey.REPORT, report)

    rolling = list(test.rolling_observations)
    # we only keep the latest of these
    oldest = min((o.run_start for o in rolling), default=0) if len(rolling) > 299 else 0
    for observation in db.rolling_observations.fetch(database_key):
        if (
            observation.run_start >= oldest
            and observation not in rolling
            and is_shown(observation.property)
        ):
            add(DatabaseEventKey.ROLLING_OBSERVATION, observation)

    def delete(key: DatabaseEventKey, value: Any, **kwargs: Any) -> None:
        events.append(
            DatabaseEvent(
                type="delete", database_key=database_key, key=key, value=value, **kwargs
            )
        )

    covering = dict(test.corpus_observations)
    for choices in db.corpus.fetch(database_key, as_bytes=True):
        key_hash = choices_hash(choices)
        in_database = [
            observation
            for observation in db.corpus_observations.fetch_all(database_key, choices)
            if is_shown(observation.property)
        ]
        known_observations = covering.pop(key_hash, [])
        if in_database and not any(o in in_database for o in known_observations):
            add(
                DatabaseEventKey.CORPUS_OBSERVATION,
                in_database[0],
                choices_hash=key_hash,
            )
        covering[key_hash] = [o for o in known_observations if o not in in_database]
    # Whatever is left was evicted or replaced. We know the values, so that handling
    # these events doesn't have to read from the database.
    for key_hash, evicted in covering.items():
        for observation in evicted:
            delete(
                DatabaseEventKey.CORPUS_OBSERVATION, observation, choices_hash=key_hash
            )

    failures = get_failures(test.nodeid, database_key)
    known = dict(test.failures)
    for reason, (failure_state, observation) in failures.items():
        if known.get(reason) != (failure_state, observation):
            add(
                (
                    DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION
                    if failure_state is FailureState.SHRUNK
                    else DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION
                ),
                observation,
            )
    if known.keys() - failures.keys():
        # deleting any failure makes us look at all of them again
        delete(DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION, None)

    fatal_failure = _get_fatal_failure(test.nodeid, database_key)
    if fatal_failure != test.fatal_failure:
        events.append(
            DatabaseEvent(
                type="delete" if fatal_failure is None else "save",
                database_key=database_key,
                key=DatabaseEventKey.FAILURE_FATAL,
                value=fatal_failure,
            )
        )
    return events


def _get_fatal_failure(nodeid: str, database_key: bytes) -> FatalFailure | None:
    assert db is not None
    failure = db.fatal_failures.fetch(database_key)
    if failure is None or not _shown_by(nodeid, database_key)(failure.nodeid):
        return None
    return failure


def get_failures(
    nodeid: str, database_key: bytes
) -> dict[str, tuple[FailureState, Observation]]:
    assert db is not None
    is_shown = _shown_by(nodeid, database_key)

    def _failure_observations(
        state: FailureState,
    ) -> dict[str, tuple[FailureState, Observation]]:
        failure_observations: dict[str, tuple[FailureState, Observation]] = {}
        for maybe_observed_choices in sorted(
            db.failures(state=state).fetch(database_key), key=len
        ):
            for observation in db.failure_observations(state=state).fetch_all(
                database_key, maybe_observed_choices
            ):
                if not is_shown(observation.property):
                    continue
                if observation.status is not ObservationStatus.FAILED:
                    # This should never happen, but database corruption *can*.
                    continue  # pragma: no cover
                # For failures, Hypothesis records the interesting_origin string
                # as the status_reason, which is how we dedupe errors upstream.
                if observation.status_reason not in failure_observations:
                    failure_observations[observation.status_reason] = (
                        state,
                        observation,
                    )

        return failure_observations

    # note: we fetch unshrunk failures first, so that a race condition can only
    # result in missing new unshrunk failures, and not a shrunk failure in a
    # transition from unshrunk to shrunk.
    return _failure_observations(FailureState.UNSHRUNK) | _failure_observations(
        FailureState.SHRUNK
    )


def _get_reports(
    nodeid: str, database_key: bytes, is_shown: Callable[[str], bool]
) -> dict[str, list[Report]]:
    assert db is not None
    reports_by_worker: dict[str, list[Report]] = defaultdict(list)
    # prefer the reports which were saved for this nodeid
    for report in sorted(
        db.reports.fetch(database_key),
        key=lambda r: (r.nodeid != nodeid, r.elapsed_time),
    ):
        if is_shown(report.nodeid) and _is_same_run(report, reports_by_worker):
            reports_by_worker[report.worker_uuid].append(report)
    return reports_by_worker


def loading_order() -> list[FuzzTarget]:
    """Every test, starting with those which were fuzzed most recently."""
    assert db is not None
    assert COLLECTION_RESULT is not None

    def last_active(target: FuzzTarget) -> float:
        # There's only one of these for each recent worker, so unlike reports this
        # is quick to read.
        progress = db.progress.fetch(target.database_key)
        return max((p.timestamp for p in progress), default=0.0)

    return sorted(COLLECTION_RESULT.fuzz_targets, key=last_active, reverse=True)


def load_initial_state(fuzz_target: FuzzTarget) -> None:
    """Load everything about this test."""
    set_test(load_test(fuzz_target))
    set_observations(fuzz_target.nodeid, *load_observations(fuzz_target))


def load_test(fuzz_target: FuzzTarget) -> Test:
    """Load everything about this test except for its observations. This doesn't change
    our state, so it's safe to call from any thread."""
    try:
        return _load_test(fuzz_target)
    except Exception:
        # We can still show the other tests. We'll look for everything that's missing
        # from this one when we next refresh.
        traceback.print_exc()
        return Test(
            database_key=fuzz_target.database_key_str,
            nodeid=fuzz_target.nodeid,
            rolling_observations=[],
            corpus_observations={},
            failures={},
            fatal_failure=None,
            reports_by_worker={},
        )


def _load_test(fuzz_target: FuzzTarget) -> Test:
    assert db is not None
    # a fuzz target (= node id) may have many database keys over time as the
    # source code of the test changes. This is only for the latest database key =
    # source code version, see other_versions() for the others.
    key = fuzz_target.database_key
    is_shown = _shown_by(fuzz_target.nodeid, key)
    reports_by_worker = _get_reports(fuzz_target.nodeid, key, is_shown)
    failures = get_failures(fuzz_target.nodeid, key)
    for _state, observation in failures.values():
        _add_patch(fuzz_target.nodeid, observation, "failing")
    return Test(
        database_key=fuzz_target.database_key_str,
        nodeid=fuzz_target.nodeid,
        rolling_observations=[],
        corpus_observations={},
        # we're abusing this argument rn. post-init the reports have type
        # ReportWithDiff, but at pre-init they have type Report. We should
        # split this into two attributes, one for Report which we pass at init
        # and one for ReportWithDiff which is set/stored post-init.
        reports_by_worker=reports_by_worker,  # type: ignore
        failures=failures,
        fatal_failure=_get_fatal_failure(fuzz_target.nodeid, key),
    )


def set_test(test: Test) -> None:
    TESTS[test.nodeid] = test
    _handle_deferred(test.nodeid)


def load_observations(
    fuzz_target: FuzzTarget,
) -> tuple[list[Observation], dict[bytes, list[Observation]]]:
    """The rolling and corpus observations of this test. Like load_test, this is safe to
    call from any thread."""
    try:
        return _load_observations(fuzz_target)
    except Exception:
        traceback.print_exc()
        return [], {}


def set_observations(
    nodeid: str,
    rolling: list[Observation],
    corpus: dict[bytes, list[Observation]],
) -> None:
    TESTS[nodeid].rolling_observations = rolling
    TESTS[nodeid].corpus_observations = corpus
    OBSERVATIONS_LOADED.add(nodeid)
    # backfill our patches for our worker thread to take care of computing
    for (observation,) in corpus.values():
        _add_patch(nodeid, observation, "covering")
    _handle_deferred(nodeid)


def _load_observations(
    fuzz_target: FuzzTarget,
) -> tuple[list[Observation], dict[bytes, list[Observation]]]:
    assert db is not None
    key = fuzz_target.database_key
    is_shown = _shown_by(fuzz_target.nodeid, key)
    rolling_observations = [
        observation
        for observation in db.rolling_observations.fetch(key)
        if is_shown(observation.property)
    ]
    corpus_observations = {
        choices_hash(choices): observations[:1]
        for choices in db.corpus.fetch(key, as_bytes=True)
        if (
            observations := [
                observation
                for observation in db.corpus_observations.fetch_all(key, choices)
                if is_shown(observation.property)
            ]
        )
    }

    return rolling_observations, corpus_observations


def other_versions(nodeid: str) -> list[Test]:
    """The history of this test from when it had other database keys, usually because
    it has been edited since, most recent first.

    These only have reports. We don't show old failures, which might be fixed.
    """
    global KNOWN_KEYS
    assert db is not None
    if KNOWN_KEYS is None:
        KNOWN_KEYS = KnownKeys(db)
    versions = []
    for key in KNOWN_KEYS.others(nodeid, TESTS[nodeid].database_key_bytes):
        is_shown = _shown_by(nodeid, key, known_keys=KNOWN_KEYS)
        reports_by_worker = _get_reports(nodeid, key, is_shown)
        if not reports_by_worker:
            continue
        versions.append(
            Test(
                database_key=convert_db_key(key, to="str"),
                nodeid=nodeid,
                rolling_observations=[],
                corpus_observations={},
                failures={},
                fatal_failure=None,
                reports_by_worker=reports_by_worker,  # type: ignore
            )
        )
        if len(versions) == MAX_VERSIONS:
            break
    return versions


def collection_status() -> list[dict[str, Any]]:
    assert COLLECTION_RESULT is not None

    status = [
        {"nodeid": target.nodeid, "status": "collected"}
        for target in COLLECTION_RESULT.fuzz_targets
    ]
    for nodeid, item in COLLECTION_RESULT.not_collected.items():
        status.append(
            {
                "nodeid": nodeid,
                "status": "not_collected",
                "status_reason": item["status_reason"],
            }
        )
    return status
