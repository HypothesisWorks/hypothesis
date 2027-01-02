# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import json
from dataclasses import dataclass, fields
from enum import Enum
from functools import cache
from typing import (
    Any,
    Literal,
    Self,
    Union,
)

from hypothesis.extra.hypofuzz.utils import convert_to_fuzzjson, environment
from hypothesis.internal.conjecture.data import Status
from hypothesis.internal.observability import (
    ObservationMetadata as HypothesisObservationMetadata,
    PredicateCounts,
    TestCaseObservation,
)


@cache
def _field_names(cls: type) -> frozenset[str]:
    return frozenset(field.name for field in fields(cls))


class FromJSON:
    """A mixin for dataclasses which we save to the database as json."""

    @classmethod
    def from_dict(cls, data: dict[str, Any], /) -> Self:
        # A worker which shares our database might be running a newer version of
        # Hypothesis than we are, or an older one, which saved other fields.
        names = _field_names(cls)  # type: ignore
        return cls(**{name: value for name, value in data.items() if name in names})

    @classmethod
    def from_json(cls, encoded: bytes, /) -> Self | None:
        try:
            return cls.from_dict(json.loads(encoded))
        except Exception:
            return None


@dataclass(frozen=True, slots=False)
class WorkerIdentity(FromJSON):
    uuid: str
    operating_system: str
    python_version: str
    hypothesis_version: str
    pid: int
    hostname: str
    pod_name: str | None
    pod_namespace: str | None
    node_name: str | None
    pod_ip: str | None
    container_id: str | None
    git_hash: str | None

    def __repr__(self) -> str:
        return f"WorkerIdentity(uuid={self.uuid!r})"

    __str__ = __repr__


@dataclass(frozen=True, slots=False)
class KnownKey(FromJSON):
    """A database key that a test has had. It changes whenever the test is edited."""

    nodeid: str
    # base64-encoded, like Report.database_key
    database_key: str
    # when we first fuzzed the test with this key
    first_seen: float


class ObservationStatus(Enum):
    PASSED = "passed"
    FAILED = "failed"
    GAVE_UP = "gave_up"


class Stability(Enum):
    STABLE = "stable"
    UNSTABLE = "unstable"
    # we'll want a third "semistable" status eventually, to represent first-time
    # cache hits (with behaviors: A B B B ... ).


# only the subset of the metadata that we store from HypothesisObservation.
@dataclass(frozen=True, slots=False)
class ObservationMetadata(FromJSON):
    traceback: str | None
    reproduction_decorator: str | None
    predicates: dict[str, PredicateCounts]
    backend: dict[str, Any]
    sys_argv: list[str]
    os_getpid: int
    imported_at: float
    data_status: "Status"
    # of a failure: the lines which were always and only run by failing test cases
    explanation: str | None = None
    # where this ran, see utils.environment(). None if we didn't record it.
    environment: str | None = None

    @classmethod
    def from_hypothesis(
        cls, metadata: HypothesisObservationMetadata, explanation: str | None = None
    ) -> "ObservationMetadata":
        return cls(
            traceback=metadata.traceback,
            reproduction_decorator=metadata.reproduction_decorator,
            predicates=metadata.predicates,
            backend=metadata.backend,
            sys_argv=metadata.sys_argv,
            os_getpid=metadata.os_getpid,
            imported_at=metadata.imported_at,
            data_status=metadata.data_status,
            explanation=explanation,
            environment=environment(),
        )


@dataclass(frozen=True, slots=False)
class Observation(FromJSON):
    # we're only storing test_case reports for now. We may store information
    # messages in the future as well.
    type: Literal["test_case"]
    status: ObservationStatus
    status_reason: str
    representation: str
    arguments: dict[str, Any]
    how_generated: str
    features: dict[str, Any]
    timing: dict[str, Any]
    metadata: ObservationMetadata
    property: str
    run_start: float
    # stability == None means we don't know the stability, because we didn't
    # re-execute this observation
    stability: Stability | None

    @classmethod
    def from_hypothesis(
        cls,
        observation: TestCaseObservation,
        stability: Stability | None = None,
        explanation: str | None = None,
    ) -> "Observation":
        return cls(
            type=observation.type,
            status=ObservationStatus(observation.status),
            status_reason=observation.status_reason,
            representation=observation.representation,
            arguments=convert_to_fuzzjson(observation.arguments),
            how_generated=observation.how_generated,
            features=convert_to_fuzzjson(observation.features),
            timing=observation.timing,
            metadata=ObservationMetadata.from_hypothesis(
                observation.metadata, explanation
            ),
            property=observation.property,
            run_start=observation.run_start,
            stability=stability,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any], /) -> Self:
        data["status"] = ObservationStatus(data["status"])
        if data["stability"] is not None:
            data["stability"] = Stability(data["stability"])
        data["metadata"]["predicates"] = {
            k: PredicateCounts(satisfied=v["satisfied"], unsatisfied=v["unsatisfied"])
            for k, v in data["metadata"]["predicates"].items()
        }
        data["metadata"] = ObservationMetadata.from_dict(data["metadata"])
        return super().from_dict(data)


class Phase(Enum):
    GENERATE = "generate"
    REPLAY = "replay"
    DISTILL = "distill"
    SHRINK = "shrink"
    FAILED = "failed"


class StatusCounts(dict):
    def __init__(self, value: dict[Status, int] | None = None) -> None:
        if value is None:
            value = dict.fromkeys(Status, 0)
        super().__init__(value)

    # add rich operators to the otherwise plain-dict of report.status_counts.
    def __add__(self, other: "StatusCounts") -> "StatusCounts":
        assert self.keys() == other.keys()
        result = StatusCounts(self)
        for status in self:
            result[status] += other[status]
        return result

    def __sub__(self, other: "StatusCounts") -> "StatusCounts":
        assert self.keys() == other.keys()
        result = StatusCounts(self)
        for status in self:
            result[status] -= other[status]
        return result

    def __le__(self, other: "StatusCounts") -> bool:
        assert self.keys() == other.keys()
        return all(self[status] <= other[status] for status in self)


@dataclass(frozen=True, slots=False)
class Report(FromJSON):
    """
    An incremental progress marker of a fuzzing campaign. We save a new report
    whenever we discover new coverage, switch phases, or something particularly
    interesting happens.
    """

    database_key: str
    nodeid: str
    elapsed_time: float
    timestamp: float
    worker_uuid: str
    status_counts: StatusCounts
    behaviors: int
    fingerprints: int
    since_new_behavior: int | None
    phase: Phase

    def __post_init__(self) -> None:
        assert self.elapsed_time >= 0, f"{self.elapsed_time=}"
        assert self.behaviors >= 0, f"{self.behaviors=}"
        assert self.fingerprints >= 0, f"{self.fingerprints=}"
        assert self.phase in Phase, f"{self.phase=}"
        if self.since_new_behavior is not None:
            assert self.since_new_behavior >= 0, f"{self.since_new_behavior=}"

    @classmethod
    def from_dict(cls, data: dict[str, Any], /) -> Self:
        data["status_counts"] = StatusCounts(
            {Status(int(k)): v for k, v in data["status_counts"].items()}
        )
        data["phase"] = Phase(data["phase"])
        # migration for old dbs
        if "since_new_branch" in data:
            data["since_new_behavior"] = data.pop("since_new_branch")
        return super().from_dict(data)


@dataclass(frozen=True, slots=False)
class ReportWithDiff(Report):
    # This fields are not stored in the database, but are computed for an
    # individual Report, relative to another Report.
    status_counts_diff: StatusCounts
    elapsed_time_diff: float
    # Clock updates due to e.g. NTP can make time.time() non-monotonic, so
    # to preserve ordering in edge cases we define `timestamp_monotonic` as
    # `max(time.time(), previous_timestamp_monotonic + elapsed_time_diff)`.
    timestamp_monotonic: float

    def __post_init__(self) -> None:
        assert all(
            count >= 0 for count in self.status_counts_diff.values()
        ), self.status_counts_diff
        assert self.elapsed_time_diff >= 0.0
        assert self.timestamp_monotonic >= 0.0

    @classmethod
    def from_reports(
        cls,
        report: Report,
        *,
        last_worker_report: Union["ReportWithDiff", None],
    ) -> "ReportWithDiff":
        last_status_counts = (
            StatusCounts()
            if last_worker_report is None
            else last_worker_report.status_counts
        )
        last_elapsed_time = (
            0.0 if last_worker_report is None else last_worker_report.elapsed_time
        )
        status_counts_diff = report.status_counts - last_status_counts
        elapsed_time_diff = report.elapsed_time - last_elapsed_time
        timestamp_monotonic = (
            report.timestamp
            if last_worker_report is None
            else max(
                report.timestamp,
                last_worker_report.timestamp_monotonic + elapsed_time_diff,
            )
        )

        assert elapsed_time_diff >= 0.0
        # note: timestamp_monotonic might be negative, if the initial
        # report.timestamp was negative, because someone set their system clock
        # to before 1969.

        return cls(
            database_key=report.database_key,
            nodeid=report.nodeid,
            elapsed_time=report.elapsed_time,
            timestamp=report.timestamp,
            worker_uuid=report.worker_uuid,
            status_counts=report.status_counts,
            behaviors=report.behaviors,
            fingerprints=report.fingerprints,
            since_new_behavior=report.since_new_behavior,
            phase=report.phase,
            status_counts_diff=status_counts_diff,
            elapsed_time_diff=elapsed_time_diff,
            timestamp_monotonic=timestamp_monotonic,
        )


class FailureState(Enum):
    SHRUNK = "shrunk"
    UNSHRUNK = "unshrunk"
    FIXED = "fixed"


@dataclass(frozen=True, slots=False)
class FatalFailure(FromJSON):
    nodeid: str
    traceback: str


@dataclass(frozen=True, slots=False)
class WorkerProgress(FromJSON):
    """
    What one worker knows about one test, for other workers to schedule by. Each
    worker replaces its own as it goes, and they outlive it.
    """

    worker_uuid: str
    # increases each time that this worker replaces its progress on this test
    sequence: int
    timestamp: float
    # Evidence about how quickly we discover behaviors only holds for the code
    # we were testing at the time.
    code_version: str
    # how long the worker had decided to fuzz this test for when it saved this, or
    # zero if it had stopped
    committed_seconds: float
    # the evidence of a bayes.BehaviorRate
    behaviors: float
    seconds: float
    total_behaviors: float
    total_seconds: float
    # about how long it would take another worker to replay the corpus
    replay_seconds: float
