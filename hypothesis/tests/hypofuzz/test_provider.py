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
import sys
import time
from collections.abc import Iterable, Sequence
from random import Random

import pytest

from hypothesis import assume, event, given, settings, strategies as st
from hypothesis._settings import local_settings
from hypothesis.control import BuildContext
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import provider
from hypothesis.extra.hypofuzz.coverage import CoverageCollector
from hypothesis.extra.hypofuzz.database import (
    ChoicesT,
    DatabaseEvent,
    DatabaseEventKey,
    FailureState,
    HypofuzzDatabase,
    Phase,
    test_keys_key,
)
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget
from hypothesis.extra.hypofuzz.provider import (
    HypofuzzProvider,
    QueuePriority,
    bucket_features,
)
from hypothesis.internal.conjecture.choice import choice_equal, choice_permitted
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.internal.conjecture.provider_conformance import (
    choice_types_constraints,
    constraints_strategy,
)
from hypothesis.internal.reflection import function_digest

from tests.common.debug import minimal
from tests.hypofuzz.strategies import nodes
from tests.hypofuzz.test_database import observations


class EmptyCoverageCollector(CoverageCollector):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


def _assert_priority(target: FuzzTarget, priorities: Sequence[QueuePriority]) -> None:
    expected = [
        priority for (priority, _choices, _extra_data) in target.provider._choices_queue
    ]
    assert expected == priorities


@given(st.integers())
def _wrapped_test(n):
    pass


def _data(
    *,
    random: Random | None = None,
    queue: Iterable[tuple[QueuePriority, ChoicesT]] = (),
) -> ConjectureData:
    data = ConjectureData(
        random=random,
        provider=HypofuzzProvider,
        # We're calling provider.per_test_case_manager
        # in test cases, which works fine when running normally through pytest,
        # but not when running through hypofuzz, since there is a sys.monitoring
        # tool collision in our coverage collection.
        #
        # We don't rely on coverage collection in these tests, so disable it to
        # support both modes of running the tests.
        provider_kw={"collector": EmptyCoverageCollector()},
    )
    assert isinstance(data.provider, HypofuzzProvider)
    # force HypofuzzProvider to load from the db now, so we can control the
    # queue for tests

    with (
        BuildContext(ConjectureData.for_choices([]), wrapped_test=_wrapped_test),
        # not actually relied upon by any of our tests, but if we don't set this
        # then hypofuzz spawns a thread for each Provider instance, which eventually
        # reaches the per-process thread limit and crashes with
        # "RuntimeError: can't start new thread".
        local_settings(settings(database=InMemoryExampleDatabase())),
    ):
        data.provider._startup()
    # remove the initial ChoiceTemplate(type="simplest") queue
    data.provider._choices_queue.clear()
    for priority, choices in queue:
        data.provider._enqueue(priority, choices)

    return data


@given(st.lists(nodes()))
@settings(deadline=None)
def test_drawing_prefix_exactly(nodes):
    # drawing exactly a prefix gives that prefix
    data = _data(queue=[(QueuePriority.COVERING, tuple(n.value for n in nodes))])
    with data.provider.per_test_case_context_manager():
        for node in nodes:
            choice = getattr(data, f"draw_{node.type}")(**node.constraints)
            assert choice_equal(node.value, choice)


@given(choice_types_constraints(), st.randoms())
@settings(deadline=None)
def test_draw_past_prefix(choice_types_constraints, random):
    # drawing past the prefix gives random (permitted) values
    choice_type, constraints = choice_types_constraints
    data = _data(random=random, queue=[(QueuePriority.COVERING, ())])

    with data.provider.per_test_case_context_manager():
        choice = getattr(data, f"draw_{choice_type}")(**constraints)

    assert choice_permitted(choice, constraints)


@given(nodes(), choice_types_constraints(), st.randoms())
@settings(deadline=None)
def test_misaligned_type(node, choice_type_constraints, random):
    # misaligning in type gives us random values
    choice_type, constraints = choice_type_constraints
    assume(choice_type != node.type)
    data = _data(random=random, queue=[(QueuePriority.COVERING, (node.value,))])

    with data.provider.per_test_case_context_manager():
        choice = getattr(data, f"draw_{choice_type}")(**constraints)

    assert choice_permitted(choice, constraints)


@given(st.data(), nodes(), st.randoms())
@settings(deadline=None)
def test_misaligned_constraints(data, node, random):
    # misaligning in constraints gives us random values
    constraints = data.draw(constraints_strategy(node.type))
    assume(not choice_permitted(node.value, constraints))

    data = _data(random=random, queue=[(QueuePriority.COVERING, (node.value,))])
    with data.provider.per_test_case_context_manager():
        choice = getattr(data, f"draw_{node.type}")(**constraints)

    assert choice_permitted(choice, constraints)


@given(st.data(), nodes(), st.randoms())
@settings(deadline=None)
def test_changed_constraints_pops_if_still_permitted(data, node, random):
    # changing constraints to something that still permits the value still pops the value
    constraints = data.draw(constraints_strategy(node.type))
    assume(choice_permitted(node.value, constraints))

    data = _data(random=random, queue=[(QueuePriority.COVERING, (node.value,))])
    with data.provider.per_test_case_context_manager():
        choice = getattr(data, f"draw_{node.type}")(**constraints)

    assert choice_equal(choice, node.value)


def test_provider_loads_from_database():
    n = 123456789
    db = InMemoryExampleDatabase()
    hypofuzz_db = HypofuzzDatabase(db)
    values = set()

    @given(st.integers())
    @settings(backend="hypofuzz", database=db, max_examples=10)
    def f(n):
        values.add(n)

    hypofuzz_db.corpus.save(function_digest(f.hypothesis.inner_test), (n,))
    f()
    assert n in values


def test_provider_deletes_old_timed_reports(monkeypatch):
    db = InMemoryExampleDatabase()
    hypofuzz_db = HypofuzzDatabase(db)
    monkeypatch.setattr(
        provider, "_should_save_timed_report", lambda elapsed_time, last_saved_at: True
    )

    @given(st.integers())
    @settings(backend="hypofuzz", database=db)
    def f(n):
        if n == 0:
            pass
        elif 0 < n <= 10:
            pass
        elif 10 < n <= 50:
            pass
        elif 50 < n <= 100:
            pass

    f()
    reports = hypofuzz_db.reports.fetch(function_digest(f.hypothesis.inner_test))
    reports = sorted(reports, key=lambda r: r.elapsed_time)

    # explicitly use `- 2` instead of `- 1` here. We do not want to compare
    # the second to last report to the last report, because the last report is
    # likely to be a timed report, in which case it is valid for it to have the
    # same behaviors and fingerprints as its predecessor.
    for i in range(len(reports) - 2):
        report1 = reports[i]
        report2 = reports[i + 1]
        assert report1.elapsed_time < report2.elapsed_time
        # non-timed reports might be saved either because they found a new behavior
        # or a new fingerprint
        assert (
            report1.behaviors < report2.behaviors
            or report1.fingerprints < report2.fingerprints
        )


def test_provider_multiple_executions():
    data = _data(
        queue=[(QueuePriority.COVERING, (1,)), (QueuePriority.COVERING, (2,))],
    )

    with data.provider.per_test_case_context_manager():
        assert data.draw_integer() == 1

    with data.provider.per_test_case_context_manager():
        assert data.draw_integer() == 2


def test_stability_replays_exact_choices():
    calls = []

    @given(st.integers())
    def test_a(n):
        if n == 10:
            pass
        calls.append(n)

    target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()
    target._execute_once(target.new_conjecture_data(choices=[10]))
    # executing again should execute the stability queue
    target.run_one()

    assert calls == [10, 10]


@pytest.mark.skipif(
    sys.version_info < (3, 12), reason="different branches without sys.monitoring"
)
def test_stability_only_adds_behaviors_on_replay():
    @given(st.integers())
    def test_a(n):
        if n == 10:
            pass

    target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()

    target._execute_once(target.new_conjecture_data(choices=[10]))
    # added to queue with QueuePriority.COVERING_REPLAY
    assert list(target.provider.corpus.behavior_counts.values()) == []

    target.run_one()
    # replaying choices=[10] from the queue for stability
    assert list(target.provider.corpus.behavior_counts.values()) == [1]

    target._execute_once(target.new_conjecture_data(choices=[10]))
    # no new behavior, so it increments behavior_counts
    assert list(target.provider.corpus.behavior_counts.values()) == [2]


def test_invalid_data_does_not_add_coverage():
    @given(st.integers())
    def test_a(x):
        if x > 0:
            pass
        else:
            pass
        assume(False)

    target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()

    for choices in [[1], [-1], *([None] * 5)]:
        target._execute_once(target.new_conjecture_data(choices=choices))
        assert not target.provider.corpus.behavior_counts
        assert not target.provider.corpus.fingerprints


def test_backend_setting_can_fail():
    db = InMemoryExampleDatabase()

    @given(st.integers())
    @settings(backend="hypofuzz", database=db)
    def f(n):
        assert n < 100, "unique identifier"

    with pytest.raises(AssertionError, match="unique identifier"):
        f()

    key = next(iter(db.data[test_keys_key]))
    hypofuzz_db = HypofuzzDatabase(db)
    failures = list(
        hypofuzz_db.failures(state=FailureState.UNSHRUNK).fetch(key)
    ) + list(hypofuzz_db.failures(state=FailureState.SHRUNK).fetch(key))
    assert failures


def test_explicit_backend_errors_without_db():
    @given(st.integers())
    @settings(database=None, backend="hypofuzz")
    def f(n):
        pass

    with pytest.raises(ValueError, match="cannot be combined with"):
        f()


def test_does_not_switch_to_generate_when_replaying(monkeypatch):
    @given(st.integers())
    def test_a(n):
        if n == 10:
            pass

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test_a, database=db)
    # rolling observations re-execute for stability. Ignore that for this test.
    monkeypatch.setattr(
        target.provider, "_should_save_rolling_observation", lambda priority: False
    )

    db.corpus.save(target.database_key, [2])
    db.corpus.save(target.database_key, [10])
    target._enter_fixtures()

    # we start in this state conceptually, except the provider hasn't loaded from
    # the db yet, so we can't assert it.
    # _assert_priority([QueuePriority.COVERING_REPLAY, QueuePriority.COVERING_REPLAY])

    # we pop the first COVERING_REPLAY element [2]. It discovers new coverage, so gets
    # re-queued as STABILITY.
    target.run_one()
    _assert_priority(target, [QueuePriority.STABILITY, QueuePriority.COVERING_REPLAY])
    assert target.provider.phase is Phase.REPLAY

    # we pop the STABILITY element [2], adding it to the corpus.
    target.run_one()
    _assert_priority(target, [QueuePriority.COVERING_REPLAY])
    assert target.provider.phase is Phase.REPLAY

    # we pop the COVERING_REPLAY element [10]. It also discovers new coverage, and
    # gets re-queued as STABILITY.
    target.run_one()
    _assert_priority(target, [QueuePriority.STABILITY])
    assert target.provider.phase is Phase.REPLAY

    # we pop the STABILITY element [10], adding it to the corpus. This completes
    # our queue.
    target.run_one()
    _assert_priority(target, [])
    assert target.provider.phase is Phase.REPLAY

    # we have no more queue elements left, so we transition into Phase.GENERATE.
    target.run_one()
    _assert_priority(target, [])
    assert target.provider.phase is Phase.GENERATE


def test_increments_since_counts_only_on_mutate():
    # test that we only increment provider.since_new_{behavior, fingerprint}
    # on mutated inputs, not on replayed inputs.
    #
    # the semantics of when exactly we reset these counts is a bit unusual.
    # We reset to 0 when we successfully replay for stability, not when we
    # first discover the new coverage.
    @given(st.integers())
    def f(n):
        if n == 10:
            pass

    target = FuzzTarget.from_hypothesis_test(
        f, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()

    assert target.provider.since_new_behavior == 0
    assert target.provider.since_new_fingerprint == 0

    target._execute_once(target.new_conjecture_data(choices=[10]))
    _assert_priority(target, [QueuePriority.STABILITY])
    assert target.provider.since_new_behavior == 1
    assert target.provider.since_new_fingerprint == 1

    target.run_one()
    _assert_priority(target, [])
    assert target.provider.since_new_behavior == 0
    assert target.provider.since_new_fingerprint == 0


def test_observation_and_corpus_stability(monkeypatch):
    @given(st.integers())
    def test_a(n):
        if n == 10:
            pass

    def _assert_stability(reasons):
        assert len(queue) == 1
        assert queue[0][0] is QueuePriority.STABILITY
        assert queue[0][2]["reasons"] == reasons

    target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    save_observations = False
    monkeypatch.setattr(
        target.provider,
        "_should_save_rolling_observation",
        lambda priority: save_observations,
    )

    queue = target.provider._choices_queue
    target._enter_fixtures()

    # this generates a single stability queue for both coverage and observability
    save_observations = True
    target._execute_once(target.new_conjecture_data(choices=[10]))
    save_observations = False
    _assert_stability({"covering", "observation"})
    target.run_one()
    assert not queue

    # no new coverage, so no stability reexecution
    target._execute_once(target.new_conjecture_data(choices=[10]))
    assert not queue

    # new coverage, but not new observation
    target._execute_once(target.new_conjecture_data(choices=[0]))
    _assert_stability({"covering"})
    target.run_one()
    assert not queue

    # new observation, but not new coveraage
    save_observations = True
    target._execute_once(target.new_conjecture_data(choices=[0]))
    save_observations = False
    _assert_stability({"observation"})
    target.run_one()
    assert not queue


def test_bucket_features():
    features = {
        "plain": "",
        "valued": 1,
        "target": 1000,
        "target:negative": -3.5,
        "target:zero": 0,
        "target:unbounded": float("inf"),
        "target:label": "not a number",
        "invalid because of a filter": "",
        "Retried draw from integers()": "",
        "Draw 1 and had to be retried": "",
    }
    assert bucket_features(features) == {
        "event:plain",
        "event:valued:1",
        "event:target:9.0",
        "event:target:negative:-1.0",
        "event:target:zero:0.0",
        "event:target:unbounded:inf",
        "event:target:label:not a number",
    }


def test_forgets_fixed_failures_which_stay_fixed():
    @given(st.integers())
    def test_a(n):
        pass

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test_a, database=db)
    key = target.database_key
    observation = minimal(observations())
    fixed = db.failures(state=FailureState.FIXED)
    fixed.save(key, (1,), dataclasses.replace(observation, run_start=0.0))
    fixed.save(key, (2,), dataclasses.replace(observation, run_start=time.time()))
    # we can't replay a failure without its observation, and leave it alone
    shrunk = db.failures(state=FailureState.SHRUNK)
    shrunk.save(key, (3,), observation)
    db.failure_observations(state=FailureState.SHRUNK).delete(key, (3,), observation)
    shrunk.save(key, (4,), observation)

    target._enter_fixtures()
    # the provider loads its queue from the database on the first test case
    target.run_one()
    while target.provider._choices_queue:
        target.run_one()

    # it has been long enough that we give up on the first, but not the second.
    # The last no longer fails, so we will check on it from time to time.
    assert set(fixed.fetch(key)) == {(2,), (4,)}
    assert list(shrunk.fetch(key)) == [(3,)]


def test_saves_observation_without_stability_when_over_budget(monkeypatch):
    @given(st.integers())
    def test_a(n):
        pass

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test_a, database=db)
    target._enter_fixtures()
    target.run_one()
    target.provider._choices_queue.clear()
    for observation in db.rolling_observations.fetch(target.database_key):
        db.rolling_observations.delete(target.database_key, observation)

    # as if we have already spent too long on checking stability
    monkeypatch.setattr(
        target.provider, "_should_save_rolling_observation", lambda priority: True
    )
    target.provider.elapsed_time = 10
    target.provider._time_in_observation_stability = 5
    target.run_one()

    (observation,) = db.rolling_observations.fetch(target.database_key)
    assert observation.stability is None


def test_ignores_coverage_which_does_not_reproduce():
    calls = 0

    @given(st.integers())
    def test_a(n):
        nonlocal calls
        calls += 1
        event("first call" if calls == 1 else "later call")

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test_a, database=db)
    target._enter_fixtures()
    target.run_one()
    _assert_priority(target, [QueuePriority.STABILITY])
    for _ in range(3):
        target.run_one()
    assert not target.provider._choices_queue

    assert "event:later call" in target.provider.corpus.behavior_counts
    assert "event:first call" not in target.provider.corpus.behavior_counts


def test_replays_what_other_workers_add_to_the_corpus():
    @given(st.integers())
    def test_a(n):
        pass

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test_a, database=db)
    target._enter_fixtures()
    provider = target.provider
    # the second run is to check that the first was stable
    for _ in range(2):
        target.run_one()
    (known,) = provider.corpus.corpus
    for choices in [tuple(known), (12345,)]:
        provider.on_event(
            DatabaseEvent("save", target.database_key, DatabaseEventKey.CORPUS, choices)
        )
    assert list(provider._inbox) == [(QueuePriority.COVERING, (12345,))]


def test_ignores_observation_from_before_the_test_case_started():
    @given(st.integers())
    def test_a(n):
        pass

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test_a, database=db)
    target._enter_fixtures()
    target.run_one()
    provider = target.provider
    ninputs = provider.ninputs
    # as when we are interrupted between two test cases
    assert provider._state is None
    provider.after_test_case(provider.most_recent_observation)
    assert provider.ninputs == ninputs
