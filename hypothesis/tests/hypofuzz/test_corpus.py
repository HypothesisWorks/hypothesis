# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for the hypofuzz library."""

import sys
from collections import Counter
from random import Random
from unittest.mock import Mock

import pytest

from hypothesis import event, given, note, strategies as st, target
from hypothesis.database import InMemoryExampleDatabase
from hypothesis.extra.hypofuzz.corpus import (
    Branch,
    Corpus,
    Fingerprint,
    NodesT,
    Status,
    sort_key,
    target_scores,
)
from hypothesis.extra.hypofuzz.database import FailureState, HypofuzzDatabase
from hypothesis.extra.hypofuzz.hypofuzz import FuzzTarget
from hypothesis.extra.hypofuzz.provider import HypofuzzProvider, InputSource
from hypothesis.internal.conjecture.data import SpanRecord, Spans
from hypothesis.internal.observability import ObservationMetadata, TestCaseObservation

from tests.common.debug import minimal
from tests.hypofuzz.common import interesting_origin
from tests.hypofuzz.strategies import nodes


def behaviors(fnames=st.sampled_from("abc")) -> st.SearchStrategy[frozenset[Branch]]:
    location = st.tuples(fnames, st.integers(0, 3), st.integers(0, 3))
    return st.frozensets(st.tuples(location, location))


def observations(
    statuses=st.sampled_from(Status),
) -> st.SearchStrategy[TestCaseObservation]:
    return st.builds(
        TestCaseObservation,
        type=st.just("test_case"),
        status=statuses.map(
            lambda status: {
                Status.OVERRUN: "gave_up",
                Status.INVALID: "gave_up",
                Status.VALID: "passed",
                Status.INTERESTING: "failed",
            }[status]
        ),
        status_reason=st.just(""),
        representation=st.just(""),
        arguments=st.just({}),
        how_generated=st.just(""),
        features=st.dictionaries(st.text(), st.integers() | st.floats()),
        metadata=st.builds(
            ObservationMetadata,
            traceback=st.just(None),
            reproduction_decorator=st.just(None),
            notes=st.just([]),
            status_reason_location=st.just(None),
            predicates=st.just({}),
            backend=st.just({}),
            sys_argv=st.just([]),
            os_getpid=st.just(0),
            imported_at=st.just(0.0),
            data_status=statuses,
            phase=st.just(""),
            interesting_origin=st.builds(interesting_origin, n=st.integers()),
            choice_nodes=st.lists(nodes()).map(tuple),
            choice_spans=st.builds(Spans, st.builds(SpanRecord)),
        ),
    )


@given(
    st.lists(
        st.tuples(
            observations(statuses=st.just(Status.VALID)), behaviors(), st.booleans()
        )
    )
)
def test_corpus_consider_coverage(args):
    corpus = Corpus(
        database=HypofuzzDatabase(InMemoryExampleDatabase()), database_key=b""
    )
    total_coverage = set()
    for observation, behaviors, save_observation in args:
        would_change_coverage = corpus.would_change_coverage(
            behaviors, observation=observation
        )
        behaviors_before = len(corpus.behavior_counts)
        fingerprints_before = len(corpus.fingerprints)
        size_before = (
            sort_key(corpus.fingerprints[behaviors])
            if behaviors in corpus.fingerprints
            else None
        )

        corpus.consider_coverage(
            behaviors, observation=observation, save_observation=save_observation
        )
        note(repr(corpus))
        corpus._check_invariants()
        total_coverage.update(behaviors)

        if would_change_coverage:
            assert (
                len(corpus.behavior_counts) > behaviors_before
                or len(corpus.fingerprints) > fingerprints_before
                or (
                    size_before is not None
                    and sort_key(corpus.fingerprints[behaviors]) < size_before
                )
            )
        else:
            assert len(corpus.behavior_counts) == behaviors_before
            assert len(corpus.fingerprints) == fingerprints_before
            assert (
                size_before is None
                or sort_key(corpus.fingerprints[behaviors]) == size_before
            )

    assert total_coverage == set(corpus.behavior_counts)


@given(
    st.lists(
        st.tuples(
            observations(statuses=st.just(Status.VALID)), behaviors(), st.booleans()
        )
    )
)
def test_corpus_covering_nodes(args):
    # the corpus tracks the *minimal* covering example for each branch. so if we
    # ever try a smaller one, the corpus should update.
    corpus = Corpus(
        database=HypofuzzDatabase(InMemoryExampleDatabase()),
        database_key=b"test-corpus-covering-nodes",
    )
    fingerprints: dict[Fingerprint, NodesT] = {}

    for observation, behaviors, save_observation in args:
        corpus.consider_coverage(
            behaviors, observation=observation, save_observation=save_observation
        )
        note(repr(corpus))
        corpus._check_invariants()

        nodes = observation.metadata.choice_nodes
        fingerprint = frozenset(behaviors)
        if fingerprint not in fingerprints:
            fingerprints[fingerprint] = nodes
        if sort_key(nodes) < sort_key(fingerprints[fingerprint]):
            event("updated size")
            fingerprints[fingerprint] = nodes

    assert fingerprints == corpus.fingerprints


@pytest.mark.skipif(
    sys.version_info < (3, 12), reason="different branches without sys.monitoring"
)
def test_corpus_keeps_branch_counts_on_new_coverage():
    @given(st.integers())
    def test_a(x):
        if x == 2:
            pass

    target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()
    provider = target.provider
    target._execute_once(target.new_conjecture_data(choices=[1]))
    # execute again to re-execute the stability queue
    target._execute_once(target.new_conjecture_data())
    assert not provider._choices_queue

    for count in range(2, 10):
        target._execute_once(target.new_conjecture_data(choices=[1]))
        # we keep incrementing arc counts if we don't find new coverage
        assert len(provider.corpus.behavior_counts) == 1
        assert list(provider.corpus.behavior_counts.values()) == [count]

    assert not provider._choices_queue
    target._execute_once(target.new_conjecture_data(choices=[2]))
    assert len(provider._choices_queue) == 1
    # execute again for stability
    target._execute_once(target.new_conjecture_data())
    assert not provider._choices_queue

    # the new behavior is much rarer than the one we already knew about
    assert list(provider.corpus.behavior_counts.values()) == [count, 1]


# TODO it would be nice to write a massive stateful test that covers all of this
# behavior - in addition to each individual test.


def test_corpus_keeps_choices_which_still_cover_something():
    valid = observations(statuses=st.just(Status.VALID))
    larger = minimal(valid, lambda o: len(o.metadata.choice_nodes) == 1)
    smaller = minimal(valid)
    a = frozenset({(("a", 0, 0), ("a", 1, 0))})
    b = frozenset({(("b", 0, 0), ("b", 1, 0))})

    corpus = Corpus(
        database=HypofuzzDatabase(InMemoryExampleDatabase()), database_key=b""
    )
    invalid = minimal(observations(statuses=st.just(Status.INVALID)))
    corpus.consider_coverage(a, observation=invalid, save_observation=False)
    assert not corpus.fingerprints

    for behaviors, observation in [(a, larger), (b, larger), (a, smaller)]:
        corpus.consider_coverage(
            behaviors, observation=observation, save_observation=False
        )
    assert corpus.fingerprints == {
        a: smaller.metadata.choice_nodes,
        b: larger.metadata.choice_nodes,
    }
    corpus._check_invariants()


def test_corpus_replaces_failure_with_smaller_one():
    failing = observations(statuses=st.just(Status.INTERESTING))
    larger = minimal(failing, lambda o: len(o.metadata.choice_nodes) == 1)
    smaller = minimal(failing)
    passing = minimal(observations(statuses=st.just(Status.VALID)))
    assert larger.metadata.interesting_origin == smaller.metadata.interesting_origin

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    corpus = Corpus(database=db, database_key=b"")
    failures = db.failures(state=FailureState.UNSHRUNK)
    larger_choices = tuple(n.value for n in larger.metadata.choice_nodes)

    corpus.consider_failure(passing)
    assert list(failures.fetch(b"")) == []
    for observation, expected in [
        (larger, larger_choices),
        (larger, larger_choices),
        (smaller, ()),
        (larger, ()),
    ]:
        corpus.consider_failure(observation)
        assert list(failures.fetch(b"")) == [expected]


def test_mutants_are_mostly_of_inputs_with_rare_behaviors():
    # Many combinations of common behaviors shouldn't distract us from a rare one,
    # and we use every input which has it rather than only the smallest.
    @given(st.integers(0, 31), st.integers(0, 2))
    def test_a(flags, rare):
        for i in range(5):
            if flags & (1 << i):
                event(f"flag {i}")
        if rare:
            event("rare")

    fuzz_target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    fuzz_target._enter_fixtures()

    def run(*choices):
        fuzz_target._execute_once(fuzz_target.new_conjecture_data(choices=choices))
        while fuzz_target.provider._choices_queue:
            # replay it, to check that it's stable
            fuzz_target._execute_once(fuzz_target.new_conjecture_data())

    for _ in range(10):
        for flags in range(32):
            run(flags, 0)
    run(1, 1)
    run(2, 1)

    corpus = fuzz_target.provider.corpus
    corpus._check_invariants()
    assert len(corpus.fingerprints) == 34
    random = Random(0)
    mutants = Counter(corpus.mutant(random) for _ in range(1000))
    # truncation keeps the first choice, so this shows which inputs we mutated
    truncated = {choices: n for choices, n in mutants.items() if len(choices) == 1}
    assert truncated[(1,)] + truncated[(2,)] > 0.7 * sum(truncated.values())
    assert min(truncated[(1,)], truncated[(2,)]) > 10


scores = st.dictionaries(st.sampled_from(["target", "target:a"]), st.integers(-2, 2))


@given(
    st.lists(
        st.tuples(
            observations(statuses=st.sampled_from([Status.INVALID, Status.VALID])),
            behaviors(),
            scores,
        )
    )
)
def test_corpus_keeps_the_best_input_for_each_target(args):
    db = HypofuzzDatabase(InMemoryExampleDatabase())
    corpus = Corpus(database=db, database_key=b"")
    best = {}
    for observation, covered, scored in args:
        # interleave these, because they share the choices in the corpus
        corpus.consider_coverage(
            covered, observation=observation, save_observation=False
        )
        corpus.consider_targets(
            scored, covered, observation=observation, save_observation=False
        )
        corpus._check_invariants()
        if observation.metadata.data_status is Status.VALID:
            for label, score in scored.items():
                for behavior in [None, *covered]:
                    key = (label, behavior)
                    best[key] = max(score, best.get(key, score))
    assert {k: v.score for k, v in corpus.targets.items()} == best
    assert len(set(db.corpus.fetch(b""))) == len(corpus.corpus)


def _fuzz_for(test, db, n):
    fuzz_target = FuzzTarget.from_hypothesis_test(test, database=HypofuzzDatabase(db))
    fuzz_target._enter_fixtures()
    for _ in range(n):
        fuzz_target.run_one()
    return fuzz_target.provider.corpus


def test_climbs_towards_better_scores_and_remembers_them():
    @given(st.lists(st.integers(0, 100), max_size=40))
    def test_a(ls):
        target(sum(ls))

    db = InMemoryExampleDatabase()
    best = _fuzz_for(test_a, db, 1500).targets["target", None]
    # we'd almost never see more than about 2200 by chance
    assert best.score > 2700

    # the best input is saved, so another worker carries on from there
    replayed = _fuzz_for(test_a, db, 50).targets["target", None]
    assert replayed.score >= best.score


def test_does_not_trust_a_score_until_it_is_repeated():
    lucky = iter([1_000_000])

    @given(st.integers(0, 10))
    def test_a(n):
        target(next(lucky, n))

    assert (
        _fuzz_for(test_a, InMemoryExampleDatabase(), 50).targets["target", None].score
        <= 10
    )


def test_target_scores_are_finite_numbers():
    observation = minimal(observations())
    observation.features.update(
        {"target": 1, "target:a": 2.5, "target:b": float("nan"), "event": 3}
    )
    assert target_scores(observation) == {"target": 1, "target:a": 2.5}


def test_climbs_even_if_mutation_does_not_discover_behaviors(monkeypatch):
    # The choice between mutation and fresh inputs only considers new behaviors, so
    # it would otherwise give up on mutation while we're steadily climbing.
    # This is a mock because we'd trace the lines of a function in this file.
    source = Mock(return_value=InputSource.BLACKBOX)
    monkeypatch.setattr(HypofuzzProvider, "_choose_source", source)

    @given(st.lists(st.integers(0, 100), max_size=40))
    def test_a(ls):
        target(sum(ls))

    corpus = _fuzz_for(test_a, InMemoryExampleDatabase(), 1500)
    assert corpus.targets["target", None].score > 2700


def test_climbs_even_if_coverage_is_always_unstable():
    calls = 0

    @given(st.lists(st.integers(0, 100), max_size=40))
    def test_a(ls):
        nonlocal calls
        calls += 1
        event(f"call {calls}")
        target(sum(ls))

    corpus = _fuzz_for(test_a, InMemoryExampleDatabase(), 1500)
    assert not corpus.fingerprints
    assert corpus.targets["target", None].score > 2700


def test_keeps_the_best_score_for_tests_with_many_combinations_of_behaviors():
    # We don't usually re-execute an input which only has a new combination of
    # behaviors, but we have to if it also has a better score.
    seen = []

    @given(st.integers(0, 4095))
    def test_a(n):
        for i in range(12):
            if n & (1 << i):
                event(f"bit {i}")
        target(n % 1009)
        seen.append(n % 1009)

    fuzz_target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    fuzz_target._enter_fixtures()
    provider = fuzz_target.provider
    for _ in range(500):
        fuzz_target.run_one()
        if not provider._choices_queue:
            assert provider.corpus.targets["target", None].score == max(seen)
    provider.corpus._check_invariants()
    assert provider.count_reexecuted < len(provider.corpus.fingerprints)
