# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import abc
import dataclasses
import hashlib
import json
import math
from collections import defaultdict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, is_dataclass
from enum import Enum
from functools import lru_cache
from typing import (
    Any,
    Literal,
    Optional,
    overload,
)

from sortedcontainers import SortedList

from hypothesis.database import (
    ExampleDatabase,
    ListenerEventT,
    choices_from_bytes,
    choices_to_bytes,
    covering_key,
    unshrunk_key,
)
from hypothesis.extra.hypofuzz.database.models import (
    FailureState,
    FatalFailure,
    KnownKey,
    Observation,
    ObservationMetadata,
    Report,
    WorkerIdentity,
    WorkerProgress,
)
from hypothesis.extra.hypofuzz.database.utils import HashableIterable, convert_db_key
from hypothesis.extra.hypofuzz.utils import wall_time
from hypothesis.internal.conjecture.choice import ChoicesT, ChoiceT

test_keys_key = b"hypofuzz.test_keys"
# every key that each test has had
known_keys_key = b"hypofuzz.known_keys"
# a set of all known worker_uuids
worker_uuids_key = b"hypofuzz.worker_uuids"
# maps worker_uuid to a singleton worker identity
worker_identity_key = b"hypofuzz.worker_identity"

reports_key = b".hypofuzz.reports"
rolling_observations_key = b".hypofuzz.observations"
corpus_key = covering_key(b"")
failures_key = b".hypofuzz.failures"
fatal_failure_key = b".hypofuzz.fatal_failure"
progress_key = b".hypofuzz.progress"
# the other keys for which this one has replayed everything
inherited_key = b".hypofuzz.inherited"


def _encode(data: Any) -> bytes:
    return bytes(json.dumps(data, cls=HypofuzzEncoder), "ascii")


def _check_observation(observation: Observation) -> None:
    # notably, not Hypothesis{Observation, Metadata}
    assert isinstance(observation, Observation)
    assert isinstance(observation.metadata, ObservationMetadata)


def choices_hash(choices: HashableIterable[ChoiceT] | bytes) -> bytes:
    return hashlib.sha1(_choices_bytes(choices)).digest()


def corpus_observation_key(
    key: bytes, choices: HashableIterable[ChoiceT] | bytes
) -> bytes:
    return _corpus_observation_key(key, _choices_bytes(choices))


def _choices_bytes(choices: HashableIterable[ChoiceT] | bytes) -> bytes:
    return choices if isinstance(choices, bytes) else choices_to_bytes(choices)


# These are cached on the serialized choices, because comparing two sequences of
# choices can compare bytes to an int, which is an error under `python -bb`.
@lru_cache(maxsize=512)
def _corpus_observation_key(key: bytes, choices_bytes: bytes) -> bytes:
    return _corpus_observation_key_from_hash(key, choices_hash(choices_bytes))


def _corpus_observation_key_from_hash(key: bytes, choices_hash: bytes) -> bytes:
    return key + corpus_key + b"." + choices_hash + b".observation"


def _failure_postfix(*, state: FailureState) -> bytes:
    # note that the postfixes here are different from failure_observation_key,
    # because the failure choice sequence keys have to line up with hypothesis.
    return {
        FailureState.SHRUNK: b"",
        FailureState.UNSHRUNK: unshrunk_key(b""),
        FailureState.FIXED: b".fixed",
    }[state]


def _failure_observation_postfix(*, state: FailureState) -> bytes:
    return (
        b"."
        + {
            FailureState.SHRUNK: b"shrunk",
            FailureState.UNSHRUNK: b"unshrunk",
            FailureState.FIXED: b"fixed",
        }[state]
    )


def failure_observation_key(
    key: bytes, choices: HashableIterable[ChoiceT] | bytes, state: FailureState
) -> bytes:
    return _failure_observation_key(key, _choices_bytes(choices), state)


@lru_cache(maxsize=512)
def _failure_observation_key(
    key: bytes, choices_bytes: bytes, state: FailureState
) -> bytes:
    return (
        key
        + failures_key
        + _failure_observation_postfix(state=state)
        + b"."
        + choices_hash(choices_bytes)
        + b".observation"
    )


class DatabaseEventKey(Enum):
    REPORT = "report"
    CORPUS = "corpus"
    FAILURE_SHRUNK = "failure_shrunk"
    FAILURE_UNSHRUNK = "failure_unshrunk"
    FAILURE_FIXED = "failure_fixed"
    FAILURE_FATAL = "failure_fatal"
    PROGRESS = "progress"

    ROLLING_OBSERVATION = "rolling_observation"
    CORPUS_OBSERVATION = "corpus_observation"
    FAILURE_SHRUNK_OBSERVATION = "failure_shrunk_observation"
    FAILURE_UNSHRUNK_OBSERVATION = "failure_unshrunk_observation"
    FAILURE_FIXED_OBSERVATION = "failure_fixed_observation"

    # TODO these two won't ever actually parse, because DatabaseEvent assumes
    # the database_key is the first 48 characters of the key. But workers don't
    # have an associated database key. We will need to refactor event parsing
    # to support database entries without a corresponding test key. We don't
    # rely on this functionality yet, though.
    WORKER_IDENTITY = "worker_identity"
    WORKER_UUID = "worker_uuid"


class DatabaseEntry:
    parse: Callable[[bytes], Any]
    key: DatabaseEventKey

    def __init__(self, database: "HypofuzzDatabase"):
        self.db = database

    @staticmethod
    @abc.abstractmethod
    def matches(full_key: bytes) -> bool:
        raise NotImplementedError


class ReportEntry(DatabaseEntry):
    parse: Any = Report.from_json
    key = DatabaseEventKey.REPORT

    @staticmethod
    def matches(full_key: bytes) -> bool:
        return full_key.endswith(reports_key)

    def save(self, key: bytes, report: Report) -> None:
        self.db.save(key + reports_key, _encode(report))

    def delete(self, key: bytes, report: Report) -> None:
        self.db.delete(key + reports_key, _encode(report))

    def fetch(self, key: bytes) -> list[Report]:
        reports = [Report.from_json(v) for v in self.db.fetch(key + reports_key)]
        return [r for r in reports if r is not None]


class RollingObservationEntry(DatabaseEntry):
    key = DatabaseEventKey.ROLLING_OBSERVATION
    parse = Observation.from_json

    @staticmethod
    def matches(full_key: bytes) -> bool:
        return full_key.endswith(rolling_observations_key)

    def __init__(self, database: "HypofuzzDatabase") -> None:
        super().__init__(database)
        # track a per-test observability buffer, so we can discard when we go over
        self._obs_buffers: dict[bytes, deque[Observation]] = defaultdict(deque)
        self._saves_until_reload: dict[bytes, int] = defaultdict(int)

    def save(self, key: bytes, observation: Observation, *, discard_over: int) -> None:
        obs_buffer = self._obs_buffers[key]
        if self._saves_until_reload[key] == 0:
            # Load from the database at first, and then occasionally because other
            # workers are saving observations too - earliest first, so we drop
            # those first.
            obs_buffer.clear()
            obs_buffer.extend(sorted(self.fetch(key), key=lambda x: x.run_start))
            self._saves_until_reload[key] = 100
        self._saves_until_reload[key] -= 1

        obs_buffer.append(observation)
        self.db.save(key + rolling_observations_key, _encode(observation))

        # If we have more elements in the buffer than we need, clear them out.
        while len(obs_buffer) > discard_over:
            self.delete(key, obs_buffer.popleft())

    def delete(self, key: bytes, observation: Observation) -> None:
        self.db.delete(key + rolling_observations_key, _encode(observation))

    def fetch(self, key: bytes) -> Iterable[Observation]:
        for value in self.db.fetch(key + rolling_observations_key):
            if observation := Observation.from_json(value):
                yield observation


class CorpusEntry(DatabaseEntry):
    parse = choices_from_bytes  # type: ignore
    key = DatabaseEventKey.CORPUS

    @staticmethod
    def matches(full_key: bytes) -> bool:
        return full_key.endswith(corpus_key)

    def save(self, key: bytes, choices: Iterable[ChoiceT]) -> None:
        self.db.save(key + corpus_key, choices_to_bytes(choices))

    def delete(self, key: bytes, choices: Iterable[ChoiceT]) -> None:
        self.db.delete(key + corpus_key, choices_to_bytes(choices))

    @overload
    def fetch(
        self, key: bytes, *, as_bytes: Literal[False] = False
    ) -> Iterable[ChoicesT]: ...

    @overload
    def fetch(self, key: bytes, *, as_bytes: Literal[True]) -> Iterable[bytes]: ...

    def fetch(
        self, key: bytes, *, as_bytes: bool = False
    ) -> Iterable[ChoicesT | bytes]:
        for value in self.db.fetch(key + corpus_key):
            if as_bytes:
                yield value
            elif (choices := choices_from_bytes(value)) is not None:
                yield choices


class CorpusObservationEntry(DatabaseEntry):
    key = DatabaseEventKey.CORPUS_OBSERVATION
    parse = Observation.from_json

    @staticmethod
    def matches(full_key: bytes) -> bool:
        return corpus_key in full_key and full_key.endswith(b".observation")

    def save(
        self,
        key: bytes,
        choices: HashableIterable[ChoiceT],
        observation: Observation,
    ) -> None:
        _check_observation(observation)
        existing_observations = list(self.fetch_all(key, choices))
        self.db.save(corpus_observation_key(key, choices), _encode(observation))
        for existing in existing_observations:
            # compare as saved: -0.0 == 0.0, but they are different entries
            if _encode(existing) != _encode(observation):
                self.delete(key, choices, existing)

    def delete(
        self, key: bytes, choices: HashableIterable[ChoiceT], observation: Observation
    ) -> None:
        _check_observation(observation)
        self.db.delete(corpus_observation_key(key, choices), _encode(observation))

    def fetch(
        self,
        key: bytes,
        choices: HashableIterable[ChoiceT] | bytes,
    ) -> Observation | None:
        # We expect there to be only a single entry. If there are multiple, we
        # arbitrarily pick one to return.
        try:
            return next(iter(self.fetch_all(key, choices)))
        except StopIteration:
            return None

    def fetch_all(
        self,
        key: bytes,
        choices: HashableIterable[ChoiceT] | bytes,
    ) -> Iterable[Observation]:
        return self._fetch_full_key(corpus_observation_key(key, choices))

    def fetch_all_by_hash(
        self, key: bytes, choices_hash: bytes
    ) -> Iterable[Observation]:
        return self._fetch_full_key(
            _corpus_observation_key_from_hash(key, choices_hash)
        )

    def _fetch_full_key(self, full_key: bytes) -> Iterable[Observation]:
        for value in self.db.fetch(full_key):
            if observation := Observation.from_json(value):
                yield observation


class FailureEntry(DatabaseEntry):
    state: FailureState
    parse = choices_from_bytes  # type: ignore

    @classmethod
    def matches(cls, full_key: bytes) -> bool:
        database_key = full_key[: DatabaseEvent.DATABASE_KEY_LENGTH]
        return full_key == database_key + _failure_postfix(state=cls.state)

    @staticmethod
    def _key(key: bytes, *, state: FailureState) -> bytes:
        return key + _failure_postfix(state=state)

    def save(
        self,
        key: bytes,
        choices: ChoicesT,
        observation: Observation | None,
    ) -> None:
        # save the observation first, because other workers look for it as soon as
        # they hear about the choices.
        if observation is not None:
            _check_observation(observation)
            existing_observations = list(
                self.db.failure_observations(state=self.state).fetch_all(key, choices)
            )
            self.db.failure_observations(state=self.state).save(
                key, choices, observation
            )
            for existing in existing_observations:
                _check_observation(existing)
                if _encode(existing) != _encode(observation):
                    self.db.failure_observations(state=self.state).delete(
                        key, choices, existing
                    )

        self.db.save(self._key(key, state=self.state), choices_to_bytes(choices))

    def delete(
        self,
        key: bytes,
        choices: ChoicesT,
    ) -> None:
        self.db.delete(self._key(key, state=self.state), choices_to_bytes(choices))
        for observation in list(
            self.db.failure_observations(state=self.state).fetch_all(key, choices)
        ):
            _check_observation(observation)
            self.db.failure_observations(state=self.state).delete(
                key, choices, observation
            )

    def fetch(self, key: bytes) -> Iterable[ChoicesT]:
        for value in self.db.fetch(self._key(key, state=self.state)):
            if (choices := choices_from_bytes(value)) is not None:
                yield choices


class FailureFixedEntry(FailureEntry):
    state = FailureState.FIXED
    key = DatabaseEventKey.FAILURE_FIXED


class FailureShrunkEntry(FailureEntry):
    state = FailureState.SHRUNK
    key = DatabaseEventKey.FAILURE_SHRUNK


class FailureUnshrunkEntry(FailureEntry):
    state = FailureState.UNSHRUNK
    key = DatabaseEventKey.FAILURE_UNSHRUNK


class FailureObservationEntry(DatabaseEntry):
    parse = Observation.from_json
    state: FailureState

    @classmethod
    def matches(cls, full_key: bytes) -> bool:
        return (
            failures_key + _failure_observation_postfix(state=cls.state)
        ) in full_key and full_key.endswith(b".observation")

    def save(self, key: bytes, choices: ChoicesT, observation: Observation) -> None:
        self.db.save(
            failure_observation_key(key, choices, state=self.state),
            _encode(observation),
        )

    def delete(self, key: bytes, choices: ChoicesT, observation: Observation) -> None:
        self.db.delete(
            failure_observation_key(key, choices, state=self.state),
            _encode(observation),
        )

    def fetch(self, key: bytes, choices: ChoicesT) -> Observation | None:
        try:
            return next(iter(self.fetch_all(key, choices)))
        except StopIteration:
            return None

    def fetch_all(self, key: bytes, choices: ChoicesT) -> Iterable[Observation]:
        for value in self.db.fetch(
            failure_observation_key(key, choices, state=self.state)
        ):
            if observation := Observation.from_json(value):
                yield observation


class FailureObservationFixedEntry(FailureObservationEntry):
    state = FailureState.FIXED
    key = DatabaseEventKey.FAILURE_FIXED_OBSERVATION


class FailureObservationShrunkEntry(FailureObservationEntry):
    state = FailureState.SHRUNK
    key = DatabaseEventKey.FAILURE_SHRUNK_OBSERVATION


class FailureObservationUnshrunkEntry(FailureObservationEntry):
    state = FailureState.UNSHRUNK
    key = DatabaseEventKey.FAILURE_UNSHRUNK_OBSERVATION


class FatalFailureEntry(DatabaseEntry):
    parse: Any = FatalFailure.from_json
    key = DatabaseEventKey.FAILURE_FATAL

    @staticmethod
    def matches(full_key: bytes) -> bool:
        return full_key.endswith(fatal_failure_key)

    def save(self, key: bytes, failure: FatalFailure) -> None:
        # we don't want to accumulate multiple fatal failures, so replace any
        # existing ones with the new one.
        self.delete(key)
        self.db.save(key + fatal_failure_key, _encode(failure))

    def delete(self, key: bytes) -> None:
        # list(), because we can't change the database while iterating over it
        for failure in list(self.fetch_all(key)):
            self.db.delete(key + fatal_failure_key, _encode(failure))

    def fetch_all(self, key: bytes) -> Iterable[FatalFailure]:
        for value in self.db.fetch(key + fatal_failure_key):
            if failure := FatalFailure.from_json(value):
                yield failure

    def fetch(self, key: bytes) -> FatalFailure | None:
        try:
            return next(iter(self.fetch_all(key)))
        except StopIteration:
            return None


class ProgressEntry(DatabaseEntry):
    parse: Any = WorkerProgress.from_json
    key = DatabaseEventKey.PROGRESS

    @staticmethod
    def matches(full_key: bytes) -> bool:
        return full_key.endswith(progress_key)

    def save(
        self, key: bytes, progress: WorkerProgress, *, replaces: WorkerProgress | None
    ) -> None:
        # save before deleting, so that our progress is never missing
        self.db.save(key + progress_key, _encode(progress))
        if replaces is not None:
            self.delete(key, replaces)

    def delete(self, key: bytes, progress: WorkerProgress) -> None:
        self.db.delete(key + progress_key, _encode(progress))

    def fetch(self, key: bytes) -> list[WorkerProgress]:
        values = map(WorkerProgress.from_json, self.db.fetch(key + progress_key))
        return [progress for progress in values if progress is not None]


class WorkerIdentityEntry(DatabaseEntry):
    parse: Any = WorkerIdentity.from_json
    key = DatabaseEventKey.WORKER_IDENTITY

    @staticmethod
    def matches(full_key: bytes) -> bool:
        return full_key.startswith(worker_identity_key)

    @staticmethod
    def _key(uuid: bytes) -> bytes:
        return worker_identity_key + b"." + uuid

    def save(self, worker_identity: WorkerIdentity) -> None:
        uuid = worker_identity.uuid.encode("ascii")
        self.delete(uuid)
        self.db.save(self._key(uuid), _encode(worker_identity))

    def delete(self, uuid: bytes) -> None:
        for worker_identity in list(self.fetch_all(uuid)):
            self.db.delete(self._key(uuid), _encode(worker_identity))

    def fetch(self, uuid: bytes) -> WorkerIdentity | None:
        try:
            return next(iter(self.fetch_all(uuid)))
        except StopIteration:
            return None

    def fetch_all(self, uuid: bytes) -> Iterable[WorkerIdentity]:
        for value in self.db.fetch(self._key(uuid)):
            if worker_identity := WorkerIdentity.from_json(value):
                yield worker_identity


class WorkerUUIDEntry(DatabaseEntry):
    parse: Any = lambda x: x
    key = DatabaseEventKey.WORKER_UUID

    @staticmethod
    def matches(full_key: bytes) -> bool:
        return full_key == worker_uuids_key

    def fetch(self) -> Iterable[bytes]:
        yield from self.db.fetch(worker_uuids_key)

    def save(self, uuid: bytes) -> None:
        self.db.save(worker_uuids_key, uuid)

    def delete(self, uuid: bytes) -> None:
        self.db.delete(worker_uuids_key, uuid)


class KnownKeyEntry:
    # Like worker identities, this isn't for a single test, so it can't be a
    # DatabaseEntry. We never need to hear about changes to it.
    def __init__(self, database: "HypofuzzDatabase") -> None:
        self.db = database

    def save(self, known_key: KnownKey) -> None:
        self.db.save(known_keys_key, _encode(known_key))

    def fetch(self) -> list[KnownKey]:
        known = [KnownKey.from_json(v) for v in self.db.fetch(known_keys_key)]
        return [k for k in known if k is not None]


class InheritedEntry:
    """The keys for which we've replayed everything into the corpus of another key,
    usually for an earlier version of the same test."""

    def __init__(self, database: "HypofuzzDatabase") -> None:
        self.db = database

    def save(self, key: bytes, inherited: bytes) -> None:
        self.db.save(key + inherited_key, inherited)

    def fetch(self, key: bytes) -> set[bytes]:
        return set(self.db.fetch(key + inherited_key))


ALL_ENTRIES: list[type[DatabaseEntry]] = [
    ReportEntry,
    RollingObservationEntry,
    CorpusEntry,
    CorpusObservationEntry,
    FailureFixedEntry,
    FailureShrunkEntry,
    FailureUnshrunkEntry,
    FailureObservationFixedEntry,
    FailureObservationShrunkEntry,
    FailureObservationUnshrunkEntry,
    FatalFailureEntry,
    ProgressEntry,
    WorkerIdentityEntry,
]


class HypofuzzEncoder(json.JSONEncoder):
    def default(self, o: object) -> object:
        if is_dataclass(o) and not isinstance(o, type):
            return dataclasses.asdict(o)
        if isinstance(o, SortedList):
            return list(o)
        if isinstance(o, Enum):
            return o.value
        return super().default(o)


@dataclass(frozen=True, slots=False)
class DatabaseEvent:
    type: Literal["save", "delete"]
    database_key: bytes
    key: DatabaseEventKey
    value: Any
    # For the observation of a choice sequence, the hash of those choices. Unlike
    # the value, we always know this when something is deleted.
    choices_hash: bytes | None = None

    # depends on hypothesis.internal.reflection.function_digest, which uses
    # hashlib.sha384 (384 bits = 48 bytes)
    DATABASE_KEY_LENGTH = 48

    @classmethod
    def from_event(cls, event: ListenerEventT, /) -> Optional["DatabaseEvent"]:
        # placate mypy
        full_key: Any
        value: Any
        event_type, (full_key, value) = event
        # unfortunately a key which is exactly equal to the database key length
        # is valid, and we can't adjust that, because that's the database key
        # hypothesis uses for failures.
        if len(full_key) < cls.DATABASE_KEY_LENGTH or (
            len(full_key) > cls.DATABASE_KEY_LENGTH
            # ord because indexing into bytes converts to int
            and full_key[cls.DATABASE_KEY_LENGTH] != ord(".")
        ):
            return None

        database_key = full_key[: cls.DATABASE_KEY_LENGTH]

        matched_entry = None
        for entry in ALL_ENTRIES:
            if entry.matches(full_key):
                matched_entry = entry
                break

        if matched_entry is None:
            return None

        if event_type == "save":
            assert value is not None

        # value might be None for event_type == "delete"
        if value is not None:
            value = matched_entry.parse(value)
            if value is None:
                # invalid parse
                return None

        return DatabaseEvent(
            type=event_type,
            database_key=database_key,
            key=matched_entry.key,
            value=value,
            choices_hash=(
                full_key.removesuffix(b".observation")[-hashlib.sha1().digest_size :]
                if full_key.endswith(b".observation")
                else None
            ),
        )


def _find_known_keys(db: "HypofuzzDatabase") -> list[KnownKey]:
    known = db.known_keys.fetch()
    recorded = {k.database_key for k in known}
    for key in db.fetch(test_keys_key):
        encoded = convert_db_key(key, to="str")
        if encoded in recorded:
            continue
        # This is from a version of HypoFuzz which didn't save known_keys, and used the
        # nodeid in almost every key, so any report will do.
        for value in db.fetch(key + reports_key):
            if (report := Report.from_json(value)) is not None:
                known.append(KnownKey(report.nodeid, encoded, report.timestamp))
                break
    return known


class KnownKeys:
    """Which database keys each test has had, as of when we create this."""

    def __init__(self, db: "HypofuzzDatabase") -> None:
        self._db = db
        # {nodeid: {database_key: first_seen}}
        self._keys: dict[str, dict[bytes, float]] = defaultdict(dict)
        for known in _find_known_keys(db):
            keys = self._keys[known.nodeid]
            key = convert_db_key(known.database_key, to="bytes")
            keys[key] = min(known.first_seen, keys.get(key, math.inf))

    def add(self, nodeid: str, database_key: bytes) -> None:
        """Record that we're about to fuzz this test, if it's new."""
        if database_key in self._keys[nodeid]:
            return
        now = wall_time()
        self._keys[nodeid][database_key] = now
        self._db.known_keys.save(
            KnownKey(nodeid, convert_db_key(database_key, to="str"), now)
        )

    def others(self, nodeid: str, database_key: bytes) -> list[bytes]:
        """The other keys that this test has had, most recent first."""
        keys = self._keys.get(nodeid, {})
        return sorted(keys.keys() - {database_key}, key=lambda k: (-keys[k], k))

    def nodeids(self, database_key: bytes) -> list[str]:
        """Each test which has had this key, starting with the first to do so."""
        first_seen = {
            nodeid: keys[database_key]
            for nodeid, keys in self._keys.items()
            if database_key in keys
        }
        return sorted(first_seen, key=lambda nodeid: (first_seen[nodeid], nodeid))


class HypofuzzDatabase:
    def __init__(self, db: ExampleDatabase) -> None:
        self._db = db
        self.reports = ReportEntry(self)
        self.rolling_observations = RollingObservationEntry(self)
        self.corpus = CorpusEntry(self)
        self.corpus_observations = CorpusObservationEntry(self)
        self.fatal_failures = FatalFailureEntry(self)
        self.progress = ProgressEntry(self)
        self.known_keys = KnownKeyEntry(self)
        self.inherited = InheritedEntry(self)
        self.worker_identities = WorkerIdentityEntry(self)
        self.worker_uuids = WorkerUUIDEntry(self)

        # access via .failures(state=...) and .failure_observations(state=...)
        # instead
        self._failures_fixed = FailureFixedEntry(self)
        self._failures_shrunk = FailureShrunkEntry(self)
        self._failures_unshrunk = FailureUnshrunkEntry(self)
        self._failure_observations_fixed = FailureObservationFixedEntry(self)
        self._failure_observations_shrunk = FailureObservationShrunkEntry(self)
        self._failure_observations_unshrunk = FailureObservationUnshrunkEntry(self)

    def __str__(self) -> str:
        return f"HypofuzzDatabase({self._db!r})"

    __repr__ = __str__

    def save(self, key: bytes, value: bytes) -> None:
        self._db.save(key, value)

    def fetch(self, key: bytes) -> Iterable[bytes]:
        yield from self._db.fetch(key)

    def flush(self) -> None:
        """Wait for a BackgroundWriteDatabase to finish writing."""
        # list(), because fetch might be a generator
        list(self._db.fetch(b""))

    def delete(self, key: bytes, value: bytes) -> None:
        self._db.delete(key, value)

    def failures(self, *, state: FailureState) -> FailureEntry:
        if state == FailureState.FIXED:
            return self._failures_fixed
        elif state == FailureState.SHRUNK:
            return self._failures_shrunk
        elif state == FailureState.UNSHRUNK:
            return self._failures_unshrunk
        else:
            raise ValueError(f"Invalid failure state: {state}")

    def failure_observations(self, *, state: FailureState) -> FailureObservationEntry:
        if state == FailureState.FIXED:
            return self._failure_observations_fixed
        elif state == FailureState.SHRUNK:
            return self._failure_observations_shrunk
        elif state == FailureState.UNSHRUNK:
            return self._failure_observations_unshrunk
        else:
            raise ValueError(f"Invalid failure state: {state}")
