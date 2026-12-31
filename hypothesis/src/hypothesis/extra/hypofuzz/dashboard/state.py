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

from collections import defaultdict
from collections.abc import Sequence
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
    Observation,
    ObservationStatus,
    Report,
    choices_hash,
)
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget

# keep in sync with dashboard.ts
SKIP_EXCEPTIONS = ("Skipped", "SkipTest")

# these two test dicts always contain the same values, just with different access
# keys

# nodeid: Test
TESTS: dict[str, "Test"] = {}
# database_key: Test
TESTS_BY_KEY: dict[bytes, "Test"] = {}
# databse_key: loaded
LOADING_STATE: dict[bytes, bool] = {}
COLLECTION_RESULT: CollectionResult | None = None
db: HypofuzzDatabase | None = None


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


def dashboard_event(db_event: DatabaseEvent) -> DashboardEventT | None:
    event: DashboardEventT | None = None
    if db_event.type == "save":
        value = db_event.value
        assert value is not None

        if db_event.key is DatabaseEventKey.REPORT:
            assert isinstance(value, Report)
            if value.nodeid not in TESTS or TESTS[value.nodeid].has_report(value):
                return None

            TESTS[value.nodeid].add_report(value)
            event = AddReportsEvent(
                nodeid=value.nodeid,
                worker_uuid=value.worker_uuid,
                reports=[dashboard_report(value)],
                stability=TESTS[value.nodeid].stability,
            )
        elif db_event.key in [
            DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION,
            DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION,
        ]:
            assert isinstance(value, Observation)
            if value.property not in TESTS:
                return None

            nodeid = value.property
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
            TESTS[nodeid].failures[value.status_reason] = (state, value)
            _add_patch(nodeid, value, "failing")
        elif db_event.key is DatabaseEventKey.ROLLING_OBSERVATION:
            assert isinstance(value, Observation)
            if value.property not in TESTS:
                return None

            observations = TESTS[value.property].rolling_observations
            if value in observations:
                return None
            # TODO store rolling_observationas as a proper logn sortedlist,
            # probably requires refactoring Test to be a proper class (not a
            # dataclass)
            observations.append(value)
            observations.sort(key=lambda o: -o.run_start)
            TESTS[value.property].rolling_observations = observations[:300]
            event = AddObservationsEvent(
                nodeid=value.property,
                observation_type="rolling",
                observations=[dashboard_observation(value)],
            )
        elif db_event.key is DatabaseEventKey.CORPUS_OBSERVATION:
            assert isinstance(value, Observation)
            if value.property not in TESTS:
                return None

            nodeid = value.property
            assert db_event.choices_hash is not None
            corpus_observations = TESTS[nodeid].corpus_observations
            existing = corpus_observations.get(db_event.choices_hash, [])
            if value in existing:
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
            if value.nodeid not in TESTS:
                return None

            TESTS[value.nodeid].fatal_failure = value
            event = SetFatalFailureEvent(
                nodeid=value.nodeid,
                fatal_failure=dashboard_fatal_failure(value),
            )
        else:
            return None
    elif db_event.type == "delete":
        if db_event.key in [
            DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION,
            DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION,
        ]:
            if db_event.database_key not in TESTS_BY_KEY:
                return None
            test = TESTS_BY_KEY[db_event.database_key]
            assert test.database_key_bytes == db_event.database_key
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
            failure_observations = get_failures(db_event.database_key)
            test.failures = failure_observations
            discard_examples(test.nodeid, "failing", keep=failure_observations)
            event = SetFailuresEvent(
                nodeid=test.nodeid, failures=dashboard_failures(failure_observations)
            )
        elif db_event.key is DatabaseEventKey.FAILURE_FATAL:
            test = TESTS_BY_KEY[db_event.database_key]
            if db_event.value not in (None, test.fatal_failure):
                return None
            test.fatal_failure = None
            event = SetFatalFailureEvent(
                nodeid=test.nodeid,
                fatal_failure=None,
            )
        elif db_event.key is DatabaseEventKey.CORPUS_OBSERVATION:
            if db_event.database_key not in TESTS_BY_KEY:
                return None
            test = TESTS_BY_KEY[db_event.database_key]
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
                test.nodeid,
                "covering",
                keep={o.representation for o in test.all_corpus_observations},
            )
            event = RemoveCorpusObservationsEvent(
                nodeid=test.nodeid,
                observations=[dashboard_observation(o) for o in removed],
            )
        else:
            return None
    else:
        raise ValueError(f"Unknown database event type: {db_event.type}")

    return event


def handle_listener_event(listener_event: ListenerEventT) -> DashboardEventT | None:
    """Update our state for this database event, and return an event describing
    the change to the frontend, if there is anything to tell it."""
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
        return None

    if not LOADING_STATE.get(db_event.database_key, False):
        # we haven't loaded initial state from this test yet in
        # load_initial_state.
        return None

    return dashboard_event(db_event)


def missed_events(database_key: bytes) -> list[DatabaseEvent]:
    """Events for whatever is in the database but not in our state. The database
    doesn't promise to tell us about every change, and we ignore those to a test
    while we're loading it."""
    assert db is not None
    test = TESTS_BY_KEY[database_key]
    events: list[DatabaseEvent] = []

    def add(key: DatabaseEventKey, value: Any, **kwargs: Any) -> None:
        events.append(
            DatabaseEvent(
                type="save", database_key=database_key, key=key, value=value, **kwargs
            )
        )

    for report in sorted(db.reports.fetch(database_key), key=lambda r: r.elapsed_time):
        if not test.has_report(report):
            add(DatabaseEventKey.REPORT, report)

    rolling = list(test.rolling_observations)
    # we only keep the latest of these
    oldest = min((o.run_start for o in rolling), default=0) if len(rolling) > 299 else 0
    for observation in db.rolling_observations.fetch(database_key):
        if observation.run_start >= oldest and observation not in rolling:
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
        in_database = list(db.corpus_observations.fetch_all(database_key, choices))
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

    failures = get_failures(database_key)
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

    fatal_failure = db.fatal_failures.fetch(database_key)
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


def get_failures(
    database_key: bytes,
) -> dict[str, tuple[FailureState, Observation]]:
    assert db is not None

    def _failure_observations(
        state: FailureState,
    ) -> dict[str, tuple[FailureState, Observation]]:
        failure_observations: dict[str, tuple[FailureState, Observation]] = {}
        for maybe_observed_choices in sorted(
            db.failures(state=state).fetch(database_key), key=len
        ):
            if observation := db.failure_observations(state=state).fetch(
                database_key, maybe_observed_choices
            ):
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


def load_initial_state(fuzz_target: FuzzTarget) -> None:
    assert db is not None
    # a fuzz target (= node id) may have many database keys over time as the
    # source code of the test changes. Show only reports from the latest
    # database key = source code version.
    #
    # We may eventually want to track the database_key history of a node id
    # and at least transfer its covering corpus across when we detect a migration,
    # as well as possibly showing a history ui in the dashboard.
    # (maybe use test_keys_key for this?)
    key = fuzz_target.database_key

    rolling_observations = list(db.rolling_observations.fetch(key))
    corpus_observations = {
        choices_hash(choices): [observation]
        for choices in db.corpus.fetch(key, as_bytes=True)
        if (observation := db.corpus_observations.fetch(key, choices)) is not None
    }

    # Tests with identical source code, e.g. in different modules, have the same
    # database key, but each worker measures its progress on them separately.
    assert COLLECTION_RESULT is not None
    other_nodeids = {t.nodeid for t in COLLECTION_RESULT.fuzz_targets} - {
        fuzz_target.nodeid
    }
    reports_by_worker = defaultdict(list)
    for report in sorted(db.reports.fetch(key), key=lambda r: r.elapsed_time):
        if report.nodeid not in other_nodeids:
            reports_by_worker[report.worker_uuid].append(report)

    failures = get_failures(key)
    fatal_failure = db.fatal_failures.fetch(key)

    # backfill our patches for our worker thread to take care of computing
    for _state, observation in failures.values():
        _add_patch(fuzz_target.nodeid, observation, "failing")
    for (observation,) in corpus_observations.values():
        _add_patch(fuzz_target.nodeid, observation, "covering")
    test = Test(
        database_key=fuzz_target.database_key_str,
        nodeid=fuzz_target.nodeid,
        rolling_observations=rolling_observations,
        corpus_observations=corpus_observations,
        # we're abusing this argument rn. post-init the reports have type
        # ReportWithDiff, but at pre-init they have type Report. We should
        # split this into two attributes, one for Report which we pass at init
        # and one for ReportWithDiff which is set/stored post-init.
        reports_by_worker=reports_by_worker,  # type: ignore
        failures=failures,
        fatal_failure=fatal_failure,
    )
    TESTS[fuzz_target.nodeid] = test
    TESTS_BY_KEY[fuzz_target.database_key] = test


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
