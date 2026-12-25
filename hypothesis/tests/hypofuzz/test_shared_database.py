# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Workers and dashboards share a database, and might not all be the same version
of Hypothesis, in the same environment, or even running at the same time."""

import dataclasses
import json
import time

import pytest

from hypothesis import event, given, settings, strategies as st
from hypothesis._settings import local_settings
from hypothesis.database import InMemoryExampleDatabase, choices_to_bytes
from hypothesis.extra.hypofuzz import provider
from hypothesis.extra.hypofuzz.corpus import Choices
from hypothesis.extra.hypofuzz.database import (
    DatabaseEvent,
    FailureState,
    HypofuzzDatabase,
    HypofuzzEncoder,
    Phase,
)
from hypothesis.extra.hypofuzz.database.database import (
    corpus_key,
    rolling_observations_key,
)
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget

from tests.common.debug import minimal
from tests.hypofuzz.test_database import observations, reports
from tests.hypofuzz.test_internals import IDENTITY


@pytest.mark.parametrize(
    "saved", [minimal(reports()), minimal(observations()), IDENTITY]
)
def test_parses_what_newer_versions_save(saved):
    encoded = json.loads(json.dumps(dataclasses.asdict(saved), cls=HypofuzzEncoder))
    encoded["from_the_future"] = 1
    if "metadata" in encoded:
        encoded["metadata"]["from_the_future"] = 1
    assert type(saved).from_json(json.dumps(encoded).encode()) == saved
    assert type(saved).from_json(b"{}") is None


DAY = 24 * 60 * 60


@pytest.fixture
def db():
    # each target uses the database from the current settings
    database = InMemoryExampleDatabase()
    with local_settings(settings(database=database)):
        yield HypofuzzDatabase(database)


def new_target(test, db):
    target = FuzzTarget.from_hypothesis_test(test, database=db)
    target._enter_fixtures()
    return target


def run_until_failure(target):
    for _ in range(1000):
        target.run_one()
        if target.has_found_failure:
            return
    raise AssertionError("did not fail")


def failures(db, target):
    return {
        state: found
        for state in FailureState
        if (found := list(db.failures(state=state).fetch(target.database_key)))
    }


class Flag:
    broken = True


@given(st.integers())
def sometimes_broken(n):
    assert n < 1000 or not Flag.broken


@pytest.fixture
def broken(monkeypatch):
    monkeypatch.setattr(Flag, "broken", True)
    return lambda value: monkeypatch.setattr(Flag, "broken", value)


def test_observations_are_timestamped(db, broken, monkeypatch):
    monkeypatch.setattr(provider.HypofuzzProvider, "ROLLING_OBSERVATION_INTERVAL", 0)
    broken(False)
    before = time.time()
    # as if by a fixture
    with monkeypatch.context() as patch:
        patch.setattr(time, "time", lambda: 0.0)
        target = new_target(sometimes_broken, db)
        for _ in range(20):
            target.run_one()
        broken(True)
        run_until_failure(target)
    after = time.time()

    key = target.database_key
    shrunk = FailureState.SHRUNK
    ((choices,),) = [db.failures(state=shrunk).fetch(key)]
    failure = db.failure_observations(state=shrunk).fetch(key, choices)
    rolling = list(db.rolling_observations.fetch(key))
    assert rolling
    assert all(before <= o.run_start <= after for o in [failure, *rolling])
    assert all(before <= r.timestamp <= after for r in db.reports.fetch(key))


@pytest.mark.parametrize("age, kept", [(7, True), (9, False)])
def test_retries_an_unshrunk_failure_for_eight_days(db, broken, monkeypatch, age, kept):
    # as if we were stopped before we could shrink it
    monkeypatch.setattr(FuzzTarget, "_shrink_failures", lambda self, found: None)
    now = time.time()
    with monkeypatch.context() as patch:
        patch.setattr(provider, "wall_time", lambda: now - age * DAY)
        target = new_target(sometimes_broken, db)
        run_until_failure(target)
    assert failures(db, target).keys() == {FailureState.UNSHRUNK}

    broken(False)
    new_target(sometimes_broken, db).run_one()
    assert failures(db, target).keys() == {FailureState.FIXED}
    new_target(sometimes_broken, db).run_one()
    assert bool(failures(db, target)) == kept


def test_shared_rolling_observations_are_bounded(db):
    observation = minimal(observations())
    workers = [HypofuzzDatabase(db._db) for _ in range(4)]
    most = 0
    for i in range(500):
        for j, worker in enumerate(workers):
            worker.rolling_observations.save(
                b"key",
                dataclasses.replace(observation, run_start=i + j / 10),
                discard_over=300,
            )
        most = max(most, len(set(db._db.fetch(b"key" + rolling_observations_key))))
    # each worker only notices what others have saved occasionally
    assert 300 <= most <= 300 + 4 * 100
    saved = [o.run_start for o in db.rolling_observations.fetch(b"key")]
    assert max(saved) == 499.3


@given(st.integers())
def rare_event(n):
    event(str(n == 123456))


@pytest.fixture
def listening(db):
    """A target which hears about each change to the database, as in a worker."""
    target = new_target(rare_event, db)

    def listener(listener_event):
        if database_event := DatabaseEvent.from_event(listener_event):
            target.provider.on_event(database_event)

    db._db.add_listener(listener)
    return target


def test_keeps_the_observation_of_another_workers_input(db, listening):
    listening.run_one()
    key = listening.database_key
    theirs = minimal(observations())
    db.corpus.save(key, (123456,))
    db.corpus_observations.save(key, (123456,), theirs)
    for _ in range(5):
        listening.run_one()
    assert (123456,) in {c.choices for c in listening.provider.corpus.corpus}
    assert list(db.corpus_observations.fetch_all(key, (123456,))) == [theirs]


def test_ignores_other_workers_inputs_until_we_start(db, listening):
    key = listening.database_key
    db.corpus.save(key, (123456,))
    assert not listening.provider._inbox
    # because we load it from the database when we do
    listening.run_one()
    assert Choices((123456,)) in listening.provider._loaded_for_replay
    # and we only replay each input from another worker once
    for _ in range(2):
        db._db._broadcast_change(("save", (key + corpus_key, choices_to_bytes((1,)))))
    assert len(listening.provider._inbox) == 1


def test_does_not_shrink_a_shrunk_failure_again(db, broken, monkeypatch):
    run_until_failure(new_target(sometimes_broken, db))

    def never(self, found):
        raise AssertionError("we have already shrunk this")

    with monkeypatch.context() as patch:
        patch.setattr(FuzzTarget, "_shrink_failures", never)
        target = new_target(sometimes_broken, db)
        target.run_one()
    assert target.has_found_failure
    assert target.provider.phase is Phase.FAILED
    assert failures(db, target) == {FailureState.SHRUNK: [(1000,)]}


def test_shrinks_a_failure_which_another_worker_did_not(db, broken, monkeypatch):
    with monkeypatch.context() as patch:
        patch.setattr(FuzzTarget, "_shrink_failures", lambda self, found: None)
        run_until_failure(new_target(sometimes_broken, db))
    target = new_target(sometimes_broken, db)
    assert failures(db, target).keys() == {FailureState.UNSHRUNK}
    target.run_one()
    assert failures(db, target) == {FailureState.SHRUNK: [(1000,)]}


def test_shrinks_a_different_failure_of_the_same_input(db):
    exception = ValueError

    @given(st.integers())
    def test(n):
        if n >= 1000:
            raise exception

    target = new_target(test, db)
    run_until_failure(target)
    exception = TypeError
    run_until_failure(new_target(test, db))

    (choices,) = db.failures(state=FailureState.SHRUNK).fetch(target.database_key)
    saved = db.failure_observations(state=FailureState.SHRUNK)
    reasons = {o.status_reason for o in saved.fetch_all(target.database_key, choices)}
    assert any("TypeError" in reason for reason in reasons)
    assert failures(db, target).keys() == {FailureState.SHRUNK}


def test_failures_are_only_fixed_where_they_were_found(db, broken, monkeypatch):
    target = new_target(sometimes_broken, db)
    run_until_failure(target)
    found = failures(db, target)
    assert found == {FailureState.SHRUNK: [(1000,)]}

    broken(False)
    with monkeypatch.context() as patch:
        patch.setattr(provider, "environment", lambda: "somewhere else")
        new_target(sometimes_broken, db).run_one()
        assert failures(db, target) == found

    new_target(sometimes_broken, db).run_one()
    assert failures(db, target) == {FailureState.FIXED: [(1000,)]}


def test_old_failures_are_fixed_anywhere(db, broken, monkeypatch):
    target = new_target(sometimes_broken, db)
    run_until_failure(target)
    broken(False)
    later = time.time() + 9 * DAY
    monkeypatch.setattr(provider, "wall_time", lambda: later)
    monkeypatch.setattr(provider, "environment", lambda: "somewhere else")
    new_target(sometimes_broken, db).run_one()
    assert failures(db, target) == {FailureState.FIXED: [(1000,)]}
