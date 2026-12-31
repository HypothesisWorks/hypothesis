# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Editing a test changes its database key, but we can still use what we found."""

import dataclasses
import linecache
import sys

import pytest

from hypothesis import given, settings, strategies as st
from hypothesis._settings import local_settings
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz.database import (
    FailureState,
    HypofuzzDatabase,
    KnownKey,
    KnownKeys,
    Phase,
    convert_db_key,
    test_keys_key,
)
from hypothesis.extra.hypofuzz.database import database
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget, FuzzWorker
from hypothesis.extra.hypofuzz.provider import MAX_INHERITED_VERSIONS, QueuePriority

from tests.common.debug import minimal
from tests.hypofuzz.common import write_test_for_this_process
from tests.hypofuzz.test_database import reports

KEYS = [bytes([i]) * 48 for i in range(10)]


@pytest.fixture
def db():
    # each target uses the database from the current settings
    example_database = InMemoryExampleDatabase()
    with local_settings(settings(database=example_database)):
        yield HypofuzzDatabase(example_database)


def new_target(test, db, *, other_keys=()):
    target = FuzzTarget.from_hypothesis_test(test, database=db)
    target.provider.other_keys = other_keys
    target._enter_fixtures()
    return target


@given(st.integers())
def rare(n):
    if n == 123456789:
        pass


@given(st.integers())
def rarely_fails(n):
    assert n != 123456789


def test_known_keys(db, monkeypatch):
    now = 0
    monkeypatch.setattr(database, "wall_time", lambda: now)
    known = KnownKeys(db)
    for nodeid, key in [("a", 0), ("b", 0), ("a", 1), ("a", 2), ("a", 0)]:
        known.add(nodeid, KEYS[key])
        now += 1
    # we only save each of them once
    assert len(db.known_keys.fetch()) == 4
    # and there's no harm in it if two workers do so at the same time
    db.known_keys.save(KnownKey("a", convert_db_key(KEYS[1], to="str"), 100))

    for keys in [known, KnownKeys(db)]:
        assert keys.others("a", KEYS[2]) == [KEYS[1], KEYS[0]]
        assert keys.others("a", KEYS[3]) == [KEYS[2], KEYS[1], KEYS[0]]
        assert keys.others("b", KEYS[0]) == []
        assert keys.others("unknown", KEYS[0]) == []


def test_finds_keys_from_before_we_recorded_them(db):
    report = dataclasses.replace(minimal(reports()), nodeid="a")
    for i, key in enumerate(KEYS[:3]):
        db.save(test_keys_key, key)
        if i != 2:  # we know nothing about this one
            db.reports.save(key, dataclasses.replace(report, timestamp=float(i)))
    db.save(KEYS[0] + b".hypofuzz.reports", b"invalid")
    KnownKeys(db).add("b", KEYS[0])
    # that's now recorded as only being used by b, and the other isn't recorded yet
    assert KnownKeys(db).others("a", KEYS[3]) == [KEYS[1]]
    assert KnownKeys(db).others("b", KEYS[3]) == [KEYS[0]]


def test_replays_inputs_from_other_versions_once(db):
    # these are from either version of the test
    for key, n in [(KEYS[0], 123456789), (KEYS[1], 5)]:
        db.corpus.save(key, (n,))
    target = new_target(rare, db, other_keys=KEYS[:2])
    provider = target.provider
    target.run_one()
    assert provider.phase is Phase.REPLAY
    while provider._inheriting:
        target.run_one()
    # we added what was useful, with an observation of its own
    saved = set(db.corpus.fetch(target.database_key))
    assert (123456789,) in saved
    assert db.corpus_observations.fetch(target.database_key, (123456789,)) is not None
    assert provider.behaviors_by_origin[QueuePriority.INHERITED] > 0
    assert provider.elapsed_time_mutated < provider.elapsed_time
    # and left the other versions as they were
    assert list(db.corpus.fetch(KEYS[0])) == [(123456789,)]

    # after that there's no need to do so again
    provider.db.flush()
    assert db.inherited.fetch(target.database_key) == set(KEYS[:2])
    target = new_target(rare, db, other_keys=KEYS[:2])
    target.run_one()
    priorities = {priority for priority, _, _ in target.provider._choices_queue}
    assert QueuePriority.INHERITED not in priorities


def test_only_looks_at_versions_which_were_not_already_inherited(db):
    for key in KEYS:
        db.corpus.save(key, (key[0],))
    # the most recent of these has already replayed the next two
    db.inherited.save(KEYS[0], KEYS[1])
    db.inherited.save(KEYS[0], KEYS[2])
    target = new_target(rare, db, other_keys=KEYS)
    target.run_one()
    expected = set(KEYS[: MAX_INHERITED_VERSIONS + 2])
    assert target.provider._inheriting == expected
    while target.provider._inheriting:
        target.run_one()
    target.provider.db.flush()
    assert db.inherited.fetch(target.database_key) == expected


@pytest.mark.parametrize("state", [FailureState.SHRUNK, FailureState.UNSHRUNK])
def test_replays_failures_from_other_versions(db, state):
    db.failures(state=state).save(KEYS[0], (123456789,), None)
    # it was fixed by the edit
    target = new_target(rare, db, other_keys=KEYS[:1])
    for _ in range(20):
        target.run_one()
    assert not target.has_found_failure
    # or it wasn't, in which case it's a failure of the current version too
    target = new_target(rarely_fails, db, other_keys=KEYS[:1])
    target.run_one()
    assert target.has_found_failure
    shrunk = db.failures(state=FailureState.SHRUNK)
    assert list(shrunk.fetch(target.database_key)) == [(123456789,)]
    # and either way, we leave the other version's failure alone
    assert list(db.failures(state=state).fetch(KEYS[0])) == [(123456789,)]


def test_worker_uses_what_it_found_before_an_edit(db, tmp_path, monkeypatch):
    code = """
from hypothesis import given, strategies as st

@given(st.integers())
def test_a(n):
    if n == 123456789:
        pass
"""
    monkeypatch.chdir(tmp_path)
    path = write_test_for_this_process(tmp_path, code)
    keys = []
    for edit in ["", "    assert n is not None\n"]:
        path.write_text(code + edit, encoding="utf-8")
        # so that we import and read the new version
        sys.modules.pop(path.stem, None)
        linecache.checkcache()
        worker = FuzzWorker(pytest_args=[path.name])
        worker.setup()
        (target,) = worker.targets.values()
        assert target.provider.other_keys == keys
        if not keys:
            db.corpus.save(target.database_key, (123456789,))
        worker.step(budget=0)
        while target.provider.phase is not Phase.GENERATE:
            target.run_one()
        target._exit_fixtures()
        target.provider.db.flush()
        db._db.clear_listeners()
        assert (123456789,) in set(db.corpus.fetch(target.database_key))
        keys.append(target.database_key)
    assert len(set(keys)) == 2
