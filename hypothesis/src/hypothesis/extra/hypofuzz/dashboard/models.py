# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from dataclasses import dataclass
from enum import IntEnum
from typing import Any, ClassVar, Literal, TypedDict

from hypothesis.extra.hypofuzz.dashboard.test import Test
from hypothesis.extra.hypofuzz.database import (
    FailureState,
    FatalFailure,
    Observation,
    ObservationStatus,
    Phase,
    Report,
    Stability,
    StatusCounts,
)


class DashboardObservationMetadata(TypedDict):
    traceback: str | None
    reproduction_decorator: str | None
    explanation: str | None


class DashboardObservation(TypedDict):
    type: str
    status: ObservationStatus
    status_reason: str
    representation: str
    arguments: dict[str, Any]
    how_generated: str
    features: dict[str, Any]
    timing: dict[str, Any]
    metadata: DashboardObservationMetadata
    property: str
    run_start: float
    stability: Stability | None


class DashboardFailure(TypedDict):
    state: FailureState
    observation: DashboardObservation


class DashboardFatalFailure(TypedDict):
    traceback: str


class DashboardReport(TypedDict):
    elapsed_time: float
    status_counts: StatusCounts
    behaviors: int
    fingerprints: int
    timestamp: float
    since_new_behavior: int | None
    phase: Phase


# We only return this in api routes. It's not actually used by or sent to
# DataProvider.tsx.
class DashboardTest(TypedDict):
    database_key: str
    nodeid: str
    rolling_observations: list[DashboardObservation]
    corpus_observations: list[DashboardObservation]
    failures: dict[str, DashboardFailure]
    fatal_failure: DashboardFatalFailure | None
    reports_by_worker: dict[str, list[DashboardReport]]
    stability: float | None


# keep in sync with DashboardEventType in DataProvider.tsx
class DashboardEventType(IntEnum):
    # minimize header frame overhead with a shared IntEnum definition between
    # python and ts.
    SET_STATUS = 1
    ADD_TESTS = 2
    ADD_REPORTS = 3
    ADD_OBSERVATIONS = 4
    ADD_FAILURES = 5
    SET_FAILURES = 6
    TEST_LOAD_FINISHED = 7
    SET_FATAL_FAILURE = 8
    REMOVE_CORPUS_OBSERVATIONS = 9
    ADD_VERSION = 10


ObservationType = Literal["rolling", "corpus"]


@dataclass
class DashboardEvent:
    type: ClassVar[DashboardEventType]


# keep in sync with TestsAction in DataProvider.tsx
class AddTestsTest(TypedDict):
    database_key: str
    nodeid: str
    failures: dict[str, DashboardFailure]
    fatal_failure: DashboardFatalFailure | None


@dataclass
class AddTestsEvent(DashboardEvent):
    type = DashboardEventType.ADD_TESTS
    tests: list[AddTestsTest]


@dataclass
class AddReportsEvent(DashboardEvent):
    type = DashboardEventType.ADD_REPORTS
    nodeid: str
    worker_uuid: str
    reports: list[DashboardReport]
    # changes with rolling observations, but the overview page doesn't get those
    stability: float | None


@dataclass
class AddVersionEvent(DashboardEvent):
    """The history of another version of this test, from before or after an edit."""

    type = DashboardEventType.ADD_VERSION
    nodeid: str
    database_key: str
    reports_by_worker: dict[str, list[DashboardReport]]


@dataclass
class AddObservationsEvent(DashboardEvent):
    type = DashboardEventType.ADD_OBSERVATIONS
    nodeid: str
    observation_type: ObservationType
    observations: list[DashboardObservation]


@dataclass
class RemoveCorpusObservationsEvent(DashboardEvent):
    type = DashboardEventType.REMOVE_CORPUS_OBSERVATIONS
    nodeid: str
    observations: list[DashboardObservation]


@dataclass
class AddFailuresEvent(DashboardEvent):
    type = DashboardEventType.ADD_FAILURES
    nodeid: str
    failures: dict[str, DashboardFailure]


@dataclass
class SetFailuresEvent(DashboardEvent):
    type = DashboardEventType.SET_FAILURES
    nodeid: str
    failures: dict[str, DashboardFailure]


@dataclass
class SetStatusEvent(DashboardEvent):
    type = DashboardEventType.SET_STATUS
    count_tests: int
    count_tests_loaded: int


@dataclass
class TestLoadFinishedEvent(DashboardEvent):
    type = DashboardEventType.TEST_LOAD_FINISHED
    nodeids: list[str]


@dataclass
class SetFatalFailureEvent(DashboardEvent):
    type = DashboardEventType.SET_FATAL_FAILURE
    nodeid: str
    fatal_failure: DashboardFatalFailure | None


DashboardEventT = (
    AddTestsEvent
    | AddReportsEvent
    | AddVersionEvent
    | AddObservationsEvent
    | RemoveCorpusObservationsEvent
    | AddFailuresEvent
    | SetFailuresEvent
    | SetStatusEvent
    | TestLoadFinishedEvent
    | SetFatalFailureEvent
)


def dashboard_observation(observation: Observation) -> DashboardObservation:
    return {
        "type": observation.type,
        "status": observation.status,
        "status_reason": observation.status_reason,
        "representation": observation.representation,
        "arguments": observation.arguments,
        "how_generated": observation.how_generated,
        "features": observation.features,
        "timing": observation.timing,
        "metadata": {
            "traceback": observation.metadata.traceback,
            "reproduction_decorator": observation.metadata.reproduction_decorator,
            "explanation": observation.metadata.explanation,
        },
        "property": observation.property,
        "run_start": observation.run_start,
        "stability": observation.stability,
    }


def dashboard_report(report: Report) -> DashboardReport:
    return {
        "elapsed_time": report.elapsed_time,
        "status_counts": report.status_counts,
        "behaviors": report.behaviors,
        "fingerprints": report.fingerprints,
        "timestamp": report.timestamp,
        "since_new_behavior": report.since_new_behavior,
        "phase": report.phase,
    }


def dashboard_test(test: Test) -> DashboardTest:
    return {
        "database_key": test.database_key,
        "nodeid": test.nodeid,
        "rolling_observations": [
            dashboard_observation(obs) for obs in test.rolling_observations
        ],
        "corpus_observations": [
            dashboard_observation(obs) for obs in test.all_corpus_observations
        ],
        "failures": dashboard_failures(test.failures),
        "fatal_failure": (
            None
            if test.fatal_failure is None
            else dashboard_fatal_failure(test.fatal_failure)
        ),
        "reports_by_worker": {
            worker_uuid: [dashboard_report(report) for report in reports]
            for worker_uuid, reports in test.reports_by_worker.items()
        },
        "stability": test.stability,
    }


def dashboard_failures(
    failures: dict[str, tuple[FailureState, Observation]],
) -> dict[str, DashboardFailure]:
    return {
        interesting_origin: DashboardFailure(
            state=state, observation=dashboard_observation(failure)
        )
        for interesting_origin, (state, failure) in failures.items()
    }


def dashboard_fatal_failure(failure: FatalFailure) -> DashboardFatalFailure:
    return {
        "traceback": failure.traceback,
    }
