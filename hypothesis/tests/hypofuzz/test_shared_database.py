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
import itertools
import json
import math
import subprocess
import time
from random import Random

import pytest

from hypothesis import event, given, settings, strategies as st
from hypothesis._settings import local_settings
from hypothesis.database import InMemoryExampleDatabase, choices_to_bytes
from hypothesis.extra.hypofuzz import hypofuzz, provider
from hypothesis.extra.hypofuzz.bayes import BehaviorRate, FirstLookPrior
from hypothesis.extra.hypofuzz.collection import collect_tests
from hypothesis.extra.hypofuzz.corpus import Choices
from hypothesis.extra.hypofuzz.database import (
    DatabaseEvent,
    FailureState,
    HypofuzzDatabase,
    HypofuzzEncoder,
    ObservationStatus,
    Phase,
    WorkerProgress,
)
from hypothesis.extra.hypofuzz.database.database import (
    corpus_key,
    rolling_observations_key,
)
from hypothesis.extra.hypofuzz.hypofuzz import (
    PROGRESS_EXPIRY,
    FuzzTarget,
    FuzzWorker,
    PeerProgress,
    _code_version,
    _git_head,
)

from tests.common.debug import minimal
from tests.hypofuzz.common import write_test_for_this_process
from tests.hypofuzz.test_database import observations, reports
from tests.hypofuzz.test_internals import IDENTITY

PROGRESS = WorkerProgress(
    worker_uuid="peer",
    sequence=0,
    timestamp=0.0,
    code_version="v1",
    committed_seconds=60.0,
    behaviors=5.0,
    seconds=50.0,
    total_behaviors=10.0,
    total_seconds=100.0,
    replay_seconds=0.0,
)


@pytest.mark.parametrize(
    "saved", [minimal(reports()), minimal(observations()), IDENTITY, PROGRESS]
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


def progress(**kwargs):
    return dataclasses.replace(PROGRESS, **{"timestamp": time.time(), **kwargs})


@pytest.fixture
def worker_and_peer(db, broken):
    """A target of ours, which has started, and one of another worker's."""
    broken(False)
    ours, peers = new_target(sometimes_broken, db), new_target(sometimes_broken, db)
    ours.run_one()

    def listener(event):
        event = DatabaseEvent.from_event(event)
        if event is not None:
            ours.provider.on_event(event)

    db._db.add_listener(listener)
    broken(True)
    return ours, peers


def never_shrink(self, found):
    raise AssertionError("another worker has done this")


def test_stops_for_a_failure_found_by_another_worker(db, monkeypatch, worker_and_peer):
    ours, peers = worker_and_peer
    run_until_failure(peers)
    found = failures(db, ours)
    monkeypatch.setattr(FuzzTarget, "_shrink_failures", never_shrink)
    ours.run_one()
    assert ours.has_found_failure
    assert failures(db, ours) == found == {FailureState.SHRUNK: [(1000,)]}


def test_does_not_rely_on_another_worker_to_shrink_a_failure(
    db, monkeypatch, worker_and_peer
):
    ours, peers = worker_and_peer
    # as if it was killed before it could
    with monkeypatch.context() as patch:
        patch.setattr(FuzzTarget, "_shrink_failures", lambda self, found: None)
        run_until_failure(peers)
    assert failures(db, ours).keys() == {FailureState.UNSHRUNK}
    assert not ours.provider._received_failures
    run_until_failure(ours)
    assert failures(db, ours)[FailureState.SHRUNK] == [(1000,)]


def test_carries_on_if_a_peers_failure_does_not_affect_us(db, broken, worker_and_peer):
    ours, peers = worker_and_peer
    run_until_failure(peers)
    found = failures(db, ours)
    broken(False)
    for _ in range(10):
        ours.run_one()
    assert not ours.has_found_failure
    assert failures(db, ours) == found


def test_refresh_finds_what_we_were_not_told_about(db, broken):
    broken(False)
    ours, peers = new_target(sometimes_broken, db), new_target(sometimes_broken, db)
    # there's nothing to refresh until we've started
    ours.refresh()
    ours.run_one()
    broken(True)
    run_until_failure(peers)
    db.corpus.save(ours.database_key, (123,))
    peers.peers.update(progress(worker_uuid="another"))
    db.progress.save(ours.database_key, progress(), replaces=None)

    ours.refresh()
    assert ours.peers.by_worker.keys() == {"peer"}
    inbox = list(ours.provider._inbox)
    assert (provider.QueuePriority.COVERING, (123,)) in inbox
    assert (provider.QueuePriority.FAILURE_SHRUNK, (1000,)) in inbox
    # we only replay each of them once
    ours.refresh()
    assert list(ours.provider._inbox) == inbox


def test_leaves_a_test_while_another_worker_shrinks_its_failure(db, monkeypatch):
    now = time.time()
    monkeypatch.setattr(hypofuzz, "wall_time", lambda: now)
    worker, (a, b) = worker_with_targets(db, 2)
    a.peers.update(progress(committed_seconds=1000))
    a.unshrunk_at = now
    assert count_choices(worker) == [0, 200]
    # and we wait if there's nothing else to do
    b.failed_fatally = True
    assert worker._choose_target() is None
    worker.step()
    assert a.provider.corpus is None

    # until they're done
    a.peers.update(progress(sequence=1, committed_seconds=0))
    assert worker._choose_target() is a
    # but what they're shrinking might be fixed in our version of the code
    a.peers.update(progress(sequence=2, committed_seconds=1000, code_version="v0"))
    a.unshrunk_at = now
    assert worker._choose_target() is a
    # or if we haven't heard from them for too long
    a.peers.update(progress(sequence=3, committed_seconds=1000))
    assert worker._choose_target() is None
    now += 4 * hypofuzz.SHRINK_HEARTBEAT
    assert worker._choose_target() is a


def test_stops_a_step_once_another_worker_is_shrinking(db, broken, monkeypatch):
    broken(False)
    monkeypatch.setattr(hypofuzz, "MIN_COMMITMENT", 60)
    worker, (target,) = worker_with_targets(db, 1)
    run_one = target.run_one

    def run_one_then_hear():
        run_one()
        target.peers.update(progress())
        target.unshrunk_at = time.time()

    monkeypatch.setattr(target, "run_one", run_one_then_hear)
    worker.step()
    assert target.provider.ninputs == 1


@pytest.mark.parametrize("started", [True, False])
def test_abandoned_failures_come_first(db, broken, monkeypatch, started):
    now = time.perf_counter()
    monkeypatch.setattr(hypofuzz, "perf_counter", lambda: now)
    worker, (target,) = worker_with_targets(db, 1)
    other = FuzzTarget.from_hypothesis_test(rare_event, database=db)
    other.rate.update(behaviors=1000, seconds=1)
    worker.targets["better"] = other
    if started:
        broken(False)
        worker._switch_to_target(target)
        target.run_one()
        broken(True)
    target.rate.update(behaviors=0, seconds=10_000)

    peer = new_target(sometimes_broken, db)
    with monkeypatch.context() as patch:
        patch.setattr(FuzzTarget, "_shrink_failures", lambda self, found: None)
        run_until_failure(peer)
    target.peers.update(progress())
    target.refresh()
    assert worker._choose_target() is other
    target.peers.update(progress(sequence=1, committed_seconds=0))
    # we give other workers a chance to take over first
    assert worker._choose_target() is other
    assert now < target.take_over_at < now + 4 * hypofuzz.SHRINK_HEARTBEAT
    now = target.take_over_at
    worker.step()
    assert failures(db, target) == {FailureState.SHRUNK: [(1000,)]}


def test_shrinking_replaces_everything_saved_for_that_failure(db):
    @given(st.integers())
    def test(n):
        assert n < 1000
        if n <= -1000:
            raise ValueError

    def run(target, n):
        target.provider._enqueue(provider.QueuePriority.COVERING, (n,))
        while target.provider._choices_queue and not target.has_found_failure:
            target.run_one()

    ours, peers = new_target(test, db), new_target(test, db)
    run(ours, 0)
    # as if this worker was stopped before it could shrink what it found
    peers._shrink_failures = lambda found: None
    run(peers, 7000)
    peers.provider.db.flush()
    assert failures(db, ours) == {FailureState.UNSHRUNK: [(7000,)]}
    # and then we find the same failure by trying to make this positive
    run(ours, -5000)
    found = failures(db, ours)
    assert found.keys() == {FailureState.SHRUNK}
    assert sorted(found[FailureState.SHRUNK]) == [(-1000,), (1000,)]


def test_deletes_our_failure_if_another_worker_deleted_its_observation(db, monkeypatch):
    target = new_target(sometimes_broken, db)
    execute = target._execute_observed

    def delete_then_execute(result):
        # as if they were cleaning up while we saved the same input
        observations = db.failure_observations(state=FailureState.UNSHRUNK)
        for choices, observation in target._unshrunk_failures():
            observations.delete(target.database_key, choices, observation)
        return execute(result)

    monkeypatch.setattr(target, "_execute_observed", delete_then_execute)
    run_until_failure(target)
    assert failures(db, target) == {FailureState.SHRUNK: [(1000,)]}


def test_does_not_replay_an_unshrunk_failure_which_was_since_shrunk(
    db, monkeypatch, worker_and_peer
):
    ours, peers = worker_and_peer
    shrink = FuzzTarget._shrink_failures

    def refresh_first(self, found):
        ours.refresh()
        assert ours.provider._received_failures
        shrink(self, found)

    with monkeypatch.context() as patch:
        patch.setattr(FuzzTarget, "_shrink_failures", refresh_first)
        run_until_failure(peers)
    monkeypatch.setattr(FuzzTarget, "_shrink_failures", never_shrink)
    ours.run_one()
    assert ours.has_found_failure


@pytest.fixture
def record_partial_shrinks(db, monkeypatch):
    """Record the inputs with an unshrunk failure after we save each of them."""
    monkeypatch.setattr(hypofuzz, "SHRINK_HEARTBEAT", 0)
    entry = db.failures(state=FailureState.UNSHRUNK)
    saved = []
    save = entry.save

    def record(key, choices, observation):
        # we only delete what we saved before once we've replaced it
        assert not saved or saved[-1] in entry.fetch(key)
        save(key, choices, observation)
        assert observation.status is ObservationStatus.FAILED
        assert str(choices[0]) in observation.representation.replace("_", "")
        if choices not in saved:
            saved.append(choices)

    monkeypatch.setattr(entry, "save", record)
    return saved


def test_saves_partial_shrinks(db, broken, monkeypatch, record_partial_shrinks):
    target = new_target(sometimes_broken, db)
    execute = target._execute_once

    def execute_until_saved(data):
        if len(record_partial_shrinks) == 2:
            raise KeyboardInterrupt
        execute(data)

    monkeypatch.setattr(target, "_execute_once", execute_until_saved)
    with pytest.raises(KeyboardInterrupt):
        run_until_failure(target)
    first, second = record_partial_shrinks
    assert abs(second[0]) < abs(first[0])
    # we replace what we saved before, and another worker can carry on from there
    assert failures(db, target) == {FailureState.UNSHRUNK: [second]}
    new_target(sometimes_broken, db).run_one()
    assert failures(db, target) == {FailureState.SHRUNK: [(1000,)]}


def test_does_not_save_flaky_partial_shrinks(
    db, broken, monkeypatch, record_partial_shrinks
):
    target = new_target(sometimes_broken, db)
    execute = target._execute_observed

    def execute_fixed(result):
        broken(False)
        try:
            return execute(result)
        finally:
            broken(True)

    monkeypatch.setattr(target, "_execute_observed", execute_fixed)
    run_until_failure(target)
    assert not record_partial_shrinks
    # so we still have what we first found
    assert failures(db, target).keys() == {FailureState.UNSHRUNK}


def test_saves_a_heartbeat_while_shrinking(db, monkeypatch):
    # each execution takes four seconds
    now = 0.0

    @given(st.lists(st.integers(), min_size=5))
    def test(ls):
        nonlocal now
        now += 4
        assert sum(ls) < 1000

    monkeypatch.setattr(hypofuzz, "perf_counter", lambda: now)
    monkeypatch.setattr(hypofuzz, "wall_time", lambda: now)
    entry = db.failures(state=FailureState.UNSHRUNK)
    save = entry.save
    times = []

    def record(key, choices, observation):
        times.append(observation.run_start)
        save(key, choices, observation)

    monkeypatch.setattr(entry, "save", record)
    run_until_failure(new_target(test, db))
    # whether or not we've made any progress since the last one
    gaps = [b - a for a, b in itertools.pairwise([*times, now])]
    assert len(gaps) >= 2
    assert min(gaps[:-1]) >= hypofuzz.SHRINK_HEARTBEAT
    assert max(gaps) < 2 * hypofuzz.SHRINK_HEARTBEAT


def test_retries_a_failure_whose_observation_is_not_saved_yet(db, worker_and_peer):
    ours, _ = worker_and_peer
    shrunk = db.failures(state=FailureState.SHRUNK)
    shrunk.save(ours.database_key, (5000,), None)
    ours.provider._enqueue_from_inbox()
    assert not ours.provider._received_failures


def test_deletes_expired_progress(db):
    target = new_target(sometimes_broken, db)
    expired = progress(timestamp=time.time() - PROGRESS_EXPIRY - 1)
    db.progress.save(target.database_key, expired, replaces=None)
    target.refresh()
    assert not target.peers.by_worker
    assert not db.progress.fetch(target.database_key)


def test_replaces_its_own_progress(db):
    target = new_target(sometimes_broken, db)
    target.save_progress(committed_seconds=5)
    target.save_progress()

    def saved():
        (only,) = db.progress.fetch(target.database_key)
        return only.sequence, only.committed_seconds, only.total_seconds

    assert saved() == (1, 0, 0)
    target.rate.update(behaviors=1, seconds=10)
    target.save_progress()
    assert saved() == (2, 0, 10)
    # but not for a little more evidence, unless we're still finding it
    target.rate.update(behaviors=1, seconds=9)
    target.save_progress()
    assert saved() == (2, 0, 10)
    target.save_progress(committed_seconds=5)
    assert saved() == (3, 5, 19)
    # and doesn't mistake itself for another worker
    target.refresh()
    assert not target.peers.by_worker


def test_peer_progress(monkeypatch):
    peers = PeerProgress()
    peers.update(progress(sequence=1, replay_seconds=3))
    peers.update(progress(worker_uuid="other", committed_seconds=0, replay_seconds=2))
    assert peers.count_active == 1
    assert peers.summary(code_version="v1").replay_seconds == 3
    # these can arrive out of order
    peers.update(progress(sequence=0, committed_seconds=0))
    assert peers.count_active == 1

    now = time.time()
    monkeypatch.setattr(hypofuzz, "wall_time", lambda: now + 61)
    assert peers.count_active == 0
    # hearing the same thing again doesn't mean that it's still running
    peers.update(progress(sequence=1))
    assert peers.count_active == 0
    peers.update(progress(sequence=2))
    assert peers.count_active == 1


def test_pools_evidence_about_the_same_code(db):
    target = new_target(sometimes_broken, db)
    target.code_version = "v1"
    assert target.pooled_rate(FirstLookPrior()).total_seconds == 0
    target.peers.update(progress())
    target.peers.update(progress(worker_uuid="other", code_version="v2"))
    assert target.pooled_rate(FirstLookPrior()).total_seconds == 100
    assert target.pooled_rate(FirstLookPrior()).total_behaviors == 10
    target.rate.update(behaviors=1, seconds=20)
    assert target.pooled_rate(FirstLookPrior()).total_seconds == 120


def worker_with_targets(db, n):
    worker = FuzzWorker(pytest_args=[])
    for i in range(n):
        target = FuzzTarget.from_hypothesis_test(sometimes_broken, database=db)
        target.code_version = "v1"
        worker.targets[f"test_{i}"] = target
    worker.random = Random(0)
    return worker, list(worker.targets.values())


def count_choices(worker, n=200):
    chosen = []
    for _ in range(n):
        worker._choose_target_at = -1
        chosen.append(worker._choose_target())
    return [chosen.count(target) for target in worker.targets.values()]


def test_avoids_new_targets_which_others_are_fuzzing(db):
    worker, (a, _) = worker_with_targets(db, 2)
    a.peers.update(progress(behaviors=0, seconds=0, total_behaviors=0, total_seconds=0))
    count_a, count_b = count_choices(worker)
    # we'd commit for MIN_COMMITMENT, which is not long
    assert count_a < count_b
    worker._switch_cost.update(5.0)
    count_a, count_b = count_choices(worker)
    assert count_a < count_b / 4


def test_avoids_targets_with_a_large_corpus_to_replay(db):
    worker, (a, b) = worker_with_targets(db, 2)
    for target, replay_seconds in [(a, 60), (b, 0)]:
        target.peers.update(
            progress(committed_seconds=0, replay_seconds=replay_seconds)
        )
    count_a, count_b = count_choices(worker)
    assert count_a < count_b / 4
    # but not if it's all there is to do
    b.failed_fatally = True
    assert worker._choose_target() is a


def test_withdraws_its_commitment_if_interrupted_while_switching(db, monkeypatch):
    worker, (target,) = worker_with_targets(db, 1)

    def interrupt():
        assert target.has_commitment
        raise KeyboardInterrupt

    monkeypatch.setattr(worker, "setup", lambda: None)
    monkeypatch.setattr(target, "_enter_fixtures", interrupt)
    with pytest.raises(KeyboardInterrupt):
        worker.start()
    (saved,) = db.progress.fetch(target.database_key)
    assert saved.committed_seconds == 0


def test_counts_the_backlog_of_a_target_we_come_back_to(db, worker_and_peer):
    target, _ = worker_and_peer
    target.provider._choices_queue.clear()
    assert target.replay_cost == 0
    for i in range(100):
        db.corpus.save(target.database_key, (i,))
    per_input = target.provider.elapsed_time / target.provider.ninputs
    assert target.replay_cost == pytest.approx(2 * per_input * 100)


def test_only_learns_what_to_expect_from_the_first_worker_there(db):
    prior = FirstLookPrior()
    target = new_target(sometimes_broken, db)
    target.code_version = "v1"
    target.peers.update(progress())
    while not target.rate.total_seconds:
        target.run_one()
        target.update_prior(prior)
    assert prior.seconds == FirstLookPrior().seconds


def test_learns_which_target_is_best_from_others(db):
    worker, (a, b) = worker_with_targets(db, 2)
    for target, rate in [(a, 0.01), (b, 1)]:
        evidence = BehaviorRate()
        evidence.update(behaviors=rate * 1000, seconds=1000)
        target.peers.update(
            progress(
                committed_seconds=0,
                behaviors=evidence.behaviors,
                seconds=evidence.seconds,
                total_behaviors=evidence.total_behaviors,
                total_seconds=evidence.total_seconds,
            )
        )
    assert count_choices(worker)[1] == 200


def test_worker_hears_from_others(db, tmp_path, monkeypatch):
    code = """
from hypothesis import given, strategies as st

@given(st.integers())
def test_a(n):
    pass

@given(st.integers())
def test_b(n):
    pass
"""
    path = write_test_for_this_process(tmp_path, code)
    monkeypatch.chdir(tmp_path)
    a, _ = collect_tests([path.name]).fuzz_targets
    db.progress.save(a.database_key, progress(), replaces=None)
    unshrunk = db.failures(state=FailureState.UNSHRUNK)
    failure = dataclasses.replace(minimal(observations()), run_start=1.0)
    unshrunk.save(a.database_key, (5,), failure)

    worker = FuzzWorker(pytest_args=[path.name])
    worker.setup()
    a, b = worker.targets.values()
    # what was saved before we started
    assert a.peers.by_worker.keys() == {"peer"}
    assert a.take_over_at is not None
    assert b.take_over_at is None
    # what we're told about
    unshrunk.save(a.database_key, (5,), dataclasses.replace(failure, run_start=2.0))
    assert a.unshrunk_at == 2
    unshrunk.delete(a.database_key, (5,))
    a.take_over_at = None
    db.progress.save(a.database_key, progress(worker_uuid="told"), replaces=None)
    assert a.peers.by_worker.keys() == {"peer", "told"}
    # and what we aren't
    db._db.clear_listeners()
    db.progress.save(a.database_key, progress(worker_uuid="not told"), replaces=None)
    worker._to_refresh = type(worker._to_refresh)([(-math.inf, a)])
    worker._choose_target_at = math.inf
    worker._current_target = b
    b._enter_fixtures()
    worker.step(budget=0)
    assert a.peers.by_worker.keys() == {"peer", "told", "not told"}

    # the others know when we start on a target, and what we've learned if we leave
    monkeypatch.setattr(hypofuzz, "MIN_COMMITMENT", 60)
    b.failed_fatally = True
    worker._choose_target_at = -math.inf
    worker.step(budget=0)
    assert worker._current_target is a
    assert a._saved_progress.committed_seconds >= 60
    while not a.provider.corpus.corpus:
        a.run_one()
    worker._switch_to_target(b)
    assert not a._saved_progress.committed_seconds
    assert a._saved_progress.total_seconds > 0
    assert a._saved_progress.replay_seconds > 0
    b._exit_fixtures()


def test_worker_with_nothing_left_to_fuzz(db, tmp_path, monkeypatch):
    code = """
import pytest
from hypothesis import given, strategies as st

@pytest.fixture
def broken():
    raise ValueError

@given(st.integers())
def test_a(broken, n):
    pass
"""
    path = write_test_for_this_process(tmp_path, code)
    monkeypatch.chdir(tmp_path)
    worker = FuzzWorker(pytest_args=[path.name])
    worker.start()
    (target,) = worker.targets.values()
    assert target.failed_fatally
    # the browser version keeps calling this
    worker.step()
    assert not target._saved_progress.committed_seconds


def test_code_version(tmp_path, monkeypatch):
    def git(*args):
        config = ["-c", "user.name=a", "-c", "user.email=a", "-c", "commit.gpgsign=no"]
        subprocess.run(["git", *config, *args], cwd=tmp_path, check=True)

    def version():
        hypofuzz._git_head.cache_clear()
        return _code_version.__wrapped__(in_directory=tmp_path)

    git("init", "-q")
    outside = version()
    assert outside == version()

    source, database = tmp_path / "a.py", tmp_path / ".hypothesis" / "saved"
    database.parent.mkdir()
    for path in [source, database]:
        path.write_text("1", encoding="utf-8")
    git("add", "-A", "-f")
    git("commit", "-qm", "a")
    committed = version()
    assert committed != outside
    database.write_text("2", encoding="utf-8")
    assert version() == committed
    source.write_text("2", encoding="utf-8")
    assert version() not in (committed, outside)

    # if we can't find out what has changed, then going by the commit is close
    _git_head(in_directory=tmp_path)
    monkeypatch.setattr(subprocess, "check_output", None)
    assert _code_version.__wrapped__(in_directory=tmp_path) == committed


def test_announces_commitments_which_might_teach_us_much(db):
    worker, (target,) = worker_with_targets(db, 1)

    def choose():
        worker._choose_target_at = -1
        assert worker._choose_target() is target
        return target._saved_progress.sequence, target._saved_progress.committed_seconds

    assert choose() == (0, hypofuzz.MIN_COMMITMENT)
    target.rate.update(behaviors=1, seconds=100)
    assert choose() == (0, hypofuzz.MIN_COMMITMENT)
    # we commit for longer if it takes longer to switch
    worker._switch_cost.update(1000)
    sequence, seconds = choose()
    assert sequence == 1
    assert seconds == pytest.approx(
        worker._choose_target_at - time.perf_counter(), abs=1
    )
    assert seconds > 1000


def test_failures_have_an_observation_once_we_hear_of_them(db, broken):
    target = new_target(sometimes_broken, db)
    heard = []

    def listener(listener_event):
        event = DatabaseEvent.from_event(listener_event)
        if event.type == "save" and event.key in keys:
            entry = db.failure_observations(state=keys[event.key])
            heard.append(entry.fetch(target.database_key, event.value))

    keys = {db.failures(state=state).key: state for state in FailureState}
    db._db.add_listener(listener)
    run_until_failure(target)
    assert len(heard) >= 2
    assert None not in heard


def test_keeps_saving_what_others_should_know(db, monkeypatch):
    target = new_target(sometimes_broken, db)
    now = time.time()
    target.save_progress(committed_seconds=10)
    target.rate.update(behaviors=1, seconds=5)
    target.refresh()
    assert target._saved_progress.sequence == 0

    # if we stay on a target for longer than we committed to
    monkeypatch.setattr(hypofuzz, "wall_time", lambda: now + 20)
    target.refresh()
    (saved,) = db.progress.fetch(target.database_key)
    assert (saved.sequence, saved.committed_seconds, saved.total_seconds) == (1, 0, 5)
    target.refresh()
    assert target._saved_progress.sequence == 1
    # or if it would expire, though we've learned little since
    monkeypatch.setattr(hypofuzz, "wall_time", lambda: now + PROGRESS_EXPIRY)
    target.refresh()
    (saved,) = db.progress.fetch(target.database_key)
    assert (saved.sequence, saved.total_seconds) == (2, 5)


def test_does_not_put_off_replaying_a_large_corpus_with_new_code(db):
    worker, (a, _) = worker_with_targets(db, 2)
    a.peers.update(progress(code_version="v0", committed_seconds=0, replay_seconds=120))
    count_a, count_b = count_choices(worker)
    assert count_a > count_b / 4
    # and once we start we have time to finish
    while worker._choose_target() is not a:
        worker._choose_target_at = -1
    assert worker._choose_target_at > time.perf_counter() + 100


def test_pools_evidence_in_the_order_it_was_saved(db):
    now = time.time()

    def pooled(*, peer_saved_at):
        target = new_target(sometimes_broken, db)
        target.code_version = "v1"
        target.save_progress()
        target.rate.update(behaviors=10, seconds=100)
        peers = progress(
            timestamp=peer_saved_at,
            behaviors=0,
            seconds=50,
            total_behaviors=0,
            total_seconds=100,
        )
        target.peers.update(peers)
        return target.pooled_rate(FirstLookPrior())

    # the more recent evidence counts for more
    assert pooled(peer_saved_at=now - 100).behaviors > (
        pooled(peer_saved_at=now + 100).behaviors
    )


def test_does_not_mark_as_fixed_what_another_worker_is_shrinking(
    db, broken, monkeypatch
):
    finder = new_target(sometimes_broken, db)
    shrink = finder._execute_once
    started = []

    def start_late(data):
        # this failure is flaky, and another worker starts while we're shrinking
        if not started and finder.provider.phase is Phase.SHRINK:
            broken(False)
            monkeypatch.setattr(hypofuzz, "process_uuid", lambda: "late")
            late = new_target(sometimes_broken, db)
            late.refresh()
            late.run_one()
            started.append(failures(db, late))
            monkeypatch.undo()
        shrink(data)

    monkeypatch.setattr(finder, "_execute_once", start_late)
    run_until_failure(finder)
    assert [found.keys() for found in started] == [{FailureState.UNSHRUNK}]
    assert failures(db, finder) == {FailureState.SHRUNK: [(1000,)]}

    # but once nobody is, we do
    broken(False)
    target = new_target(sometimes_broken, db)
    unshrunk = db.failures(state=FailureState.UNSHRUNK)
    unshrunk.save(target.database_key, (5000,), shrunk_observation(db, target))
    for _ in range(3):
        target.run_one()
    assert failures(db, target).keys() == {FailureState.FIXED}


def shrunk_observation(db, target):
    entry = db.failure_observations(state=FailureState.SHRUNK)
    return entry.fetch(target.database_key, (1000,))


def test_ignores_commitments_from_long_ago():
    peers = PeerProgress()
    peers.update(progress(timestamp=time.time() - 1000, committed_seconds=100))
    assert peers.count_active == 0
    # though its clock might be a little different to ours
    for sequence, offset in enumerate([-30, 30, 10_000], start=1):
        peers.update(
            progress(
                sequence=sequence, timestamp=time.time() + offset, committed_seconds=5
            )
        )
        assert peers.count_active == 1


def test_shrinks_a_failure_despite_another_which_is_already_shrunk(db):
    fails_for_negatives = False

    @given(st.integers())
    def test(n):
        assert n < 1000
        if n <= -1000 and fails_for_negatives:
            raise ValueError

    target = new_target(test, db)
    run_until_failure(target)
    assert failures(db, target) == {FailureState.SHRUNK: [(1000,)]}
    # as if some worker found the other failure, but was stopped before it shrank it
    fails_for_negatives = True
    db.failures(state=FailureState.UNSHRUNK).save(
        target.database_key, (-5000,), shrunk_observation(db, target)
    )

    new_target(test, db).run_one()
    found = failures(db, target)
    assert found.keys() == {FailureState.SHRUNK}
    assert sorted(found[FailureState.SHRUNK]) == [(-1000,), (1000,)]
