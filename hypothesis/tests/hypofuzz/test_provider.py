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
from unittest.mock import Mock

import pytest

from hypothesis import assume, event, given, settings, strategies as st
from hypothesis._settings import local_settings
from hypothesis.control import BuildContext
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import provider
from hypothesis.extra.hypofuzz.bayes import BehaviorRate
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
    InputSource,
    QueuePriority,
    bucket_features,
)
from hypothesis.internal.branches import Tracer
from hypothesis.internal.conjecture.choice import (
    Hole,
    choice_equal,
    choice_permitted,
)
from hypothesis.internal.conjecture.data import ConjectureData
from hypothesis.internal.conjecture.mutators import randomize_span
from hypothesis.internal.conjecture.provider_conformance import (
    choice_types_constraints,
    constraints_strategy,
)
from hypothesis.internal.reflection import function_digest

from tests.common.debug import minimal
from tests.hypofuzz.common import fuzz_target
from tests.hypofuzz.strategies import nodes
from tests.hypofuzz.test_database import observations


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
    prefix: ChoicesT = (),
) -> ConjectureData:
    data = ConjectureData(
        random=random,
        prefix=prefix,
        provider=HypofuzzProvider,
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
    # remove the initial queue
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

    provider = data.provider
    with provider.per_test_case_context_manager():
        assert data.draw_integer() == 1

    # each test case has a ConjectureData of its own
    provider._cd = data = ConjectureData(random=None, provider=provider)
    with provider.per_test_case_context_manager():
        assert data.draw_integer() == 2


def test_provider_leaves_what_hypothesis_is_already_replaying():
    # as when Hypothesis replays a known failure with this backend
    data = _data(queue=[(QueuePriority.COVERING, (1,))], prefix=(5,))
    with data.provider.per_test_case_context_manager():
        assert data.draw_integer() == 5
    # and its own choices are there for the next test case
    assert [choices for _, choices, _ in data.provider._choices_queue] == [(1,)]


def test_provider_replays_its_own_choices_after_an_empty_prefix():
    # as when Hypothesis generates with this backend
    data = _data(queue=[(QueuePriority.COVERING, (1,))], prefix=())
    with data.provider.per_test_case_context_manager():
        assert data.draw_integer() == 1


def test_provider_draws_afresh_where_its_choices_do_not_fit():
    values = set()
    for seed in range(20):
        data = _data(
            random=Random(seed), queue=[(QueuePriority.COVERING, ("a", 200, 3))]
        )
        with data.provider.per_test_case_context_manager():
            values.add((data.draw_integer(0, 100), data.draw_integer(0, 100)))
            assert data.draw_integer(0, 100) == 3
    assert len(values) > 10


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


def test_explicit_backend_errors_if_it_cannot_collect_coverage(monkeypatch):
    monkeypatch.setattr(Tracer, "can_trace", staticmethod(lambda: False))

    @given(st.integers())
    @settings(database=InMemoryExampleDatabase(), backend="hypofuzz")
    def f(n):
        pass

    with pytest.raises(RuntimeError, match="cannot collect the branch coverage"):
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

    target._execute_once(target.new_conjecture_data(choices=[10]))
    _assert_priority(target, [QueuePriority.STABILITY])
    assert target.provider.since_new_behavior == 1

    target.run_one()
    _assert_priority(target, [])
    assert target.provider.since_new_behavior == 0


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


@pytest.mark.parametrize("p_unstable", [0, 0.3])
def test_rarely_checks_combinations_of_behaviors_if_a_test_is_stable(p_unstable):
    random = Random(0)

    @given(st.integers(0, 1023))
    def test_a(flags):
        for i in range(10):
            if flags & (1 << i):
                event(f"flag {i}")
        event(f"unstable {random.random() < p_unstable}")

    target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()
    provider = target.provider
    was_checking = False
    for _ in range(1000):
        known = set(provider.corpus.behavior_counts) if provider.corpus else set()
        target.run_one()
        # we never believe in a new behavior until we've seen it twice
        if provider.corpus.behavior_counts.keys() - known:
            assert was_checking
        was_checking = bool(provider._choices_queue)
    provider.corpus._check_invariants()

    n_fingerprints = len(provider.corpus.fingerprints)
    assert n_fingerprints > 100
    if p_unstable:
        # we checked everything that we kept, as well as those which we didn't
        assert provider.count_reexecuted >= n_fingerprints + provider.count_unstable
        assert provider.count_unstable > 0
    else:
        assert provider.count_reexecuted < n_fingerprints / 2
        assert provider.count_unstable == 0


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


def _target_with_holes(monkeypatch):
    seen = []

    @given(st.lists(st.integers(0, 3)), st.text("ab"))
    def test_a(ls, s):
        seen.append((ls, s))

    target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()

    def run(choices):
        def test_case_choices():
            target.provider._start_phase(Phase.GENERATE)
            return (choices, None, None)

        monkeypatch.setattr(target.provider, "_test_case_choices", test_case_choices)
        data = target.new_conjecture_data()
        target._execute_once(data)
        ran.append(data)
        return seen[-1]

    ran = []
    choices = (True, 1, True, 2, False, "ab")
    assert run(choices) == ([1, 2], "ab")
    return run, choices, ran[-1].spans


def test_fills_a_hole_and_keeps_the_choices_around_it(monkeypatch):
    run, choices, spans = _target_with_holes(monkeypatch)
    expected = {
        (0, 5): lambda ls, s: s == "ab",
        (1, 2): lambda ls, s: len(ls) == 2 and ls[1] == 2 and s == "ab",
        (3, 4): lambda ls, s: len(ls) == 2 and ls[0] == 1 and s == "ab",
        (5, 6): lambda ls, s: ls == [1, 2],
    }
    seen = set()
    for seed in range(100):
        mutant = randomize_span(choices, spans, Random(seed))
        (start,) = (i for i, c in enumerate(mutant) if isinstance(c, Hole))
        end = start + len(choices) - len(mutant) + 1
        results = [run(mutant) for _ in range(20)]
        assert len({repr(result) for result in results}) > 1
        assert all(expected[start, end](*result) for result in results)
        seen.add((start, end))
    assert seen == expected.keys()


def test_fills_the_holes_of_an_inserted_item(monkeypatch):
    run, choices, spans = _target_with_holes(monkeypatch)
    (element,) = {s.label for s in spans if (s.start, s.end) == (1, 2)}
    mutant = (True, Hole(label=element), *choices)
    for _ in range(10):
        ls, s = run(mutant)
        assert (ls[1:], s) == ([1, 2], "ab")


def test_treats_an_unclaimed_hole_as_a_misalignment(monkeypatch):
    run, choices, _spans = _target_with_holes(monkeypatch)
    ls, s = run((Hole(label=12345), *choices[1:]))
    assert isinstance(ls, list)
    assert isinstance(s, str)


def _count_mutation(provider, n=1000):
    return [provider._choose_source() for _ in range(n)].count(InputSource.MUTATION)


def test_no_mutation_without_a_corpus():
    provider = _data(random=Random(0)).provider
    provider.source_rates[InputSource.MUTATION].update(behaviors=100, seconds=1)
    assert _count_mutation(provider) == 0


@pytest.mark.parametrize("scale", [0.001, 1, 1000])
def test_favors_the_source_which_is_discovering_more(scale):
    @given(st.integers())
    def f(n):
        pass

    target = fuzz_target(f)
    provider = target.provider
    # the second run is to check that the first was stable
    for _ in range(2):
        target.run_one()
    assert provider.corpus.fingerprints
    provider.random = Random(0)

    def observe(*, blackbox=None, mutation=None):
        provider.source_rates = {source: BehaviorRate() for source in InputSource}
        for source, behaviors in [
            (InputSource.BLACKBOX, blackbox),
            (InputSource.MUTATION, mutation),
        ]:
            if behaviors is not None:
                provider.source_rates[source].update(
                    behaviors=behaviors, seconds=100 * scale
                )

    # we still explore the source which looks worse
    observe(blackbox=10, mutation=25)
    assert 900 < _count_mutation(provider) < 1000
    observe(blackbox=25, mutation=10)
    assert 0 < _count_mutation(provider) < 100
    observe(blackbox=0, mutation=0)
    assert 400 < _count_mutation(provider) < 600
    # and one which we haven't tried, however fast the test is
    observe(mutation=40)
    assert 500 < _count_mutation(provider) < 750


@pytest.mark.parametrize("source", InputSource)
def test_credits_the_source_of_each_input(source, monkeypatch):
    # large enough that we won't draw the same value twice
    @given(st.binary(min_size=16, max_size=16))
    def f(b):
        event(b.hex())
        event(f"again {b.hex()}")

    target = fuzz_target(f)
    provider = target.provider
    target.run_one()  # discovers something
    target.run_one()  # and re-executes it for stability
    _assert_priority(target, [])
    # but we had no choice of source, because there was nothing to mutate
    for rate in provider.source_rates.values():
        assert rate.total_behaviors == rate.total_seconds == 0

    # Before Python 3.12 we would trace functions defined here, but not a Mock, and
    # they only run the first time, so each input would look unstable.
    monkeypatch.setattr(provider, "_choose_source", Mock(return_value=source))
    monkeypatch.setattr(
        provider.corpus, "mutant", Mock(return_value=(b"0123456789abcdef",))
    )
    provider.source_rates = {source: BehaviorRate() for source in InputSource}
    rate = provider.source_rates[source]
    (other,) = (r for s, r in provider.source_rates.items() if s is not source)

    target.run_one()
    seconds = rate.total_seconds
    assert seconds > 0
    assert rate.total_behaviors == 0
    _assert_priority(target, [QueuePriority.STABILITY])
    target.run_one()
    assert rate.total_behaviors == 2
    # re-executing for stability isn't time spent on this source
    assert rate.total_seconds == seconds
    assert other.total_behaviors == other.total_seconds == 0


def test_an_empty_mutant_is_a_fresh_input(monkeypatch):
    @given(st.integers())
    def f(n):
        pass

    target = fuzz_target(f)
    provider = target.provider
    for _ in range(2):
        target.run_one()
    choose = Mock(return_value=InputSource.MUTATION)
    monkeypatch.setattr(provider, "_choose_source", choose)
    monkeypatch.setattr(provider.corpus, "mutant", Mock(return_value=()))
    before = provider.source_rates[InputSource.BLACKBOX].total_seconds
    elapsed = provider.elapsed_time_mutated
    target.run_one()
    after = provider.source_rates[InputSource.BLACKBOX].total_seconds
    assert after - before == pytest.approx(provider.elapsed_time_mutated - elapsed)


def test_replayed_inputs_have_no_source():
    @given(st.integers())
    def f(n):
        event(str(n))

    target = fuzz_target(f)
    target._execute_once(target.new_conjecture_data(choices=[10]))
    target.run_one()
    assert "event:10" in target.provider.corpus.behavior_counts
    for rate in target.provider.source_rates.values():
        assert rate.total_behaviors == rate.total_seconds == 0
