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
import json
import math
from enum import Enum
from types import SimpleNamespace

import pytest
from sortedcontainers import SortedList

from hypothesis import given, strategies as st
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz.corpus import Choices
from hypothesis.extra.hypofuzz.database import (
    FailureState,
    FatalFailure,
    HypofuzzDatabase,
    HypofuzzEncoder,
    Observation,
    Report,
    StatusCounts,
    WorkerIdentity,
)
from hypothesis.extra.hypofuzz.database.database import (
    DatabaseEvent,
    worker_uuids_key,
)
from hypothesis.extra.hypofuzz.database.utils import convert_db_key
from hypothesis.extra.hypofuzz.utils import (
    FUZZJSON_INF,
    FUZZJSON_NAN,
    FUZZJSON_NINF,
    convert_to_fuzzjson,
)
from hypothesis.internal.conjecture.data import Status

from tests.common.debug import minimal
from tests.hypofuzz.test_database import observations


class Color(Enum):
    RED = "red"


def test_convert_to_fuzzjson():
    value = {"a": [math.inf, -math.inf, math.nan, 1.5], "b": Color.RED, "c": None}
    assert convert_to_fuzzjson(value) == {
        "a": [FUZZJSON_INF, FUZZJSON_NINF, FUZZJSON_NAN, 1.5],
        "b": "red",
        "c": None,
    }
    with pytest.raises(ValueError, match="unknown type"):
        convert_to_fuzzjson(object())


@given(st.binary())
def test_convert_db_key_roundtrips(key):
    assert convert_db_key(convert_db_key(key, to="str"), to="bytes") == key


def test_convert_db_key_rejects_other_conversions():
    with pytest.raises(ValueError, match="Invalid conversion"):
        convert_db_key(b"", to="int")


@pytest.mark.parametrize("cls", [WorkerIdentity, Observation, Report, FatalFailure])
def test_models_ignore_unparseable_json(cls):
    assert cls.from_json(b"not json") is None


def test_report_migrates_since_new_branch():
    data = {
        "database_key": "",
        "nodeid": "test",
        "elapsed_time": 0.0,
        "timestamp": 0.0,
        "worker_uuid": "",
        "status_counts": {str(status.value): 0 for status in Status},
        "behaviors": 0,
        "fingerprints": 0,
        "since_new_branch": 3,
        "phase": "generate",
    }
    assert Report.from_json(json.dumps(data).encode()).since_new_behavior == 3


def test_worker_identity_repr():
    identity = SimpleNamespace(uuid="abc")
    assert WorkerIdentity.__repr__(identity) == "WorkerIdentity(uuid='abc')"


def test_status_counts_arithmetic():
    one = StatusCounts(dict.fromkeys(Status, 1))
    two = one + one
    assert two - one == one
    assert one <= two
    assert not two <= one


def test_choices_behaves_like_its_sequence():
    choices = Choices((1, b"a"))
    assert len(choices) == 2
    assert choices[1] == b"a"
    assert list(choices) == [1, b"a"]
    assert str(choices) == "Choices((1, b'a'))"
    assert choices != (1, b"a")
    assert choices != Choices((b"", b"a"))


def test_encoder():
    encoded = json.dumps(
        {"list": SortedList([2, 1]), "enum": Color.RED}, cls=HypofuzzEncoder
    )
    assert json.loads(encoded) == {"list": [1, 2], "enum": "red"}
    with pytest.raises(TypeError):
        json.dumps(object(), cls=HypofuzzEncoder)


def test_database_rejects_invalid_failure_state():
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    assert "InMemoryExampleDatabase" in repr(db)
    with pytest.raises(ValueError, match="Invalid failure state"):
        db.failures(state="shrunk")
    with pytest.raises(ValueError, match="Invalid failure state"):
        db.failure_observations(state="shrunk")
    fixed = db.failure_observations(state=FailureState.FIXED)
    assert fixed.fetch(b"key", (1,)) is None


IDENTITY = WorkerIdentity(
    uuid="abc",
    operating_system="",
    python_version="",
    hypothesis_version="",
    pid=0,
    hostname="",
    pod_name=None,
    pod_namespace=None,
    node_name=None,
    pod_ip=None,
    container_id=None,
    git_hash=None,
)


def test_worker_entries():
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    assert db.worker_identities.fetch(b"abc") is None
    db.worker_identities.save(IDENTITY)
    db.worker_identities.save(dataclasses.replace(IDENTITY, pid=1))
    assert [i.pid for i in db.worker_identities.fetch_all(b"abc")] == [1]
    db.worker_uuids.save(b"abc")
    assert list(db.worker_uuids.fetch()) == [b"abc"]
    db.worker_uuids.delete(b"abc")
    assert list(db.worker_uuids.fetch()) == []


def test_fatal_failure_replaces_previous():
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    assert db.fatal_failures.fetch(b"key") is None
    db.fatal_failures.save(b"key", FatalFailure(nodeid="test", traceback="first"))
    db.fatal_failures.save(b"key", FatalFailure(nodeid="test", traceback="second"))
    assert [f.traceback for f in db.fatal_failures.fetch_all(b"key")] == ["second"]


@given(observations(), observations())
def test_corpus_observation_replaces_previous(first, second):
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    assert db.corpus_observations.fetch(b"key", (1,)) is None
    db.corpus_observations.save(b"key", (1,), first)
    # saving it again doesn't delete it
    db.corpus_observations.save(b"key", (1,), first)
    assert list(db.corpus_observations.fetch_all(b"key", (1,))) == [first]
    db.corpus_observations.save(b"key", (1,), second)
    assert list(db.corpus_observations.fetch_all(b"key", (1,))) == [second]


@given(
    st.lists(observations(), min_size=3, max_size=3, unique_by=lambda o: o.run_start)
)
def test_rolling_observations_discard_oldest(observations):
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    for observation in observations:
        db.rolling_observations.save(b"key", observation, discard_over=2)
    assert len(list(db.rolling_observations.fetch(b"key"))) == 2


def test_corpus_entry():
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    db.corpus.save(b"key", (1,))
    (as_bytes,) = db.corpus.fetch(b"key", as_bytes=True)
    assert isinstance(as_bytes, bytes)
    db.corpus.delete(b"key", (1,))
    assert list(db.corpus.fetch(b"key")) == []


@pytest.mark.parametrize(
    "event",
    [
        # too short to have a database key
        ("save", (b"short", b"")),
        # no entry matches this key
        ("save", (b"k" * DatabaseEvent.DATABASE_KEY_LENGTH + b".unknown", b"")),
        # the key isn't followed by a separator
        ("save", (b"k" * DatabaseEvent.DATABASE_KEY_LENGTH + b"x", b"")),
        # the value doesn't parse
        (
            "save",
            (b"k" * DatabaseEvent.DATABASE_KEY_LENGTH + b".hypofuzz.reports", b"{"),
        ),
    ],
)
def test_ignores_database_events_it_does_not_understand(event):
    assert DatabaseEvent.from_event(event) is None


@pytest.mark.parametrize("state", [None, FailureState.SHRUNK])
def test_observation_replaces_one_which_is_equal_but_saved_differently(state):
    first = dataclasses.replace(minimal(observations()), run_start=0.0)
    second = dataclasses.replace(first, run_start=-0.0)
    assert first == second
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    if state is None:
        entry, saved = db.corpus_observations, db.corpus_observations
    else:
        entry, saved = db.failures(state=state), db.failure_observations(state=state)
    entry.save(b"key", (1,), first)
    entry.save(b"key", (1,), second)
    assert len(list(saved.fetch_all(b"key", (1,)))) == 1


@given(observations())
def test_saving_a_failure_twice_keeps_its_observation(observation):
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    failures = db.failures(state=FailureState.SHRUNK)
    for _ in range(2):
        failures.save(b"key", (1,), observation)
    saved = db.failure_observations(state=FailureState.SHRUNK)
    assert list(saved.fetch_all(b"key", (1,))) == [observation]
    failures.delete(b"key", (1,))
    assert list(saved.fetch_all(b"key", (1,))) == []


class UnparseableDatabase(InMemoryExampleDatabase):
    def fetch(self, key):
        yield b"\xff"


def test_ignores_values_it_cannot_parse():
    db = HypofuzzDatabase(UnparseableDatabase())
    assert db.reports.fetch(b"key") == []
    assert list(db.rolling_observations.fetch(b"key")) == []
    assert list(db.corpus.fetch(b"key")) == []
    assert db.corpus_observations.fetch(b"key", (1,)) is None
    for state in FailureState:
        assert list(db.failures(state=state).fetch(b"key")) == []
        assert db.failure_observations(state=state).fetch(b"key", (1,)) is None
    assert db.fatal_failures.fetch(b"key") is None
    assert db.worker_identities.fetch(b"abc") is None


def test_failure_without_observation():
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    failures = db.failures(state=FailureState.UNSHRUNK)
    failures.save(b"key", (1,), None)
    assert list(failures.fetch(b"key")) == [(1,)]
    observations = db.failure_observations(state=FailureState.UNSHRUNK)
    assert observations.fetch(b"key", (1,)) is None


def test_worker_uuids_entry_matches_its_key():
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    assert db.worker_uuids.matches(worker_uuids_key)
    assert not db.worker_uuids.matches(b"key" + worker_uuids_key)
