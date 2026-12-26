# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

import textwrap
import unittest
from random import Random

import _pytest
import pytest

from hypothesis import given, strategies as st
from hypothesis.database import DirectoryBasedExampleDatabase, InMemoryExampleDatabase
from hypothesis.extra.hypofuzz import hypofuzz
from hypothesis.extra.hypofuzz.corpus import Corpus
from hypothesis.extra.hypofuzz.database import FailureState, HypofuzzDatabase
from hypothesis.extra.hypofuzz.hypofuzz import FailedFatally, FuzzTarget, FuzzWorker
from hypothesis.extra.hypofuzz.provider import QueuePriority
from hypothesis.internal.conjecture.data import Status

from tests.hypofuzz.common import (
    collect,
    fuzz,
    setup_test_code,
    wait_for,
    wait_for_test_key,
)


def test_fuzz_one_process():
    # This is a terrible test but better than nothing
    @given(st.integers())
    def test_a(x):
        pass

    fp = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    fp._enter_fixtures()
    for _ in range(100):
        fp.run_one()

    # We expect that this test will always pass; check that.
    assert fp.provider.status_counts[Status.INTERESTING] == 0


def _mutants(test, *, at_least, n=300):
    target = FuzzTarget.from_hypothesis_test(
        test, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()
    # until it has an input for each way that the test can go
    for _ in range(1000):
        target.run_one()
        corpus = target.provider.corpus
        if len(corpus.fingerprints) >= at_least:
            break
    random = Random(0)
    return corpus, [corpus.mutant(random) for _ in range(n)]


def test_mutants_follow_the_structure_of_an_input():
    @given(st.lists(st.integers(0, 3)))
    def test_a(ls):
        if len(ls) > 2:
            pass
        if 3 in ls:
            pass

    corpus, mutants = _mutants(test_a, at_least=2)
    assert corpus.spans.keys() == corpus.fingerprints.keys()
    assert len(corpus.fingerprints) > 1
    # some mutants add, remove or rearrange whole elements
    elements = [
        m for m in mutants if m and all(m[i] is True for i in range(0, len(m) - 1, 2))
    ]
    assert len({len(m) for m in elements}) > 3


def test_mutants_edit_within_a_string():
    @given(st.text(min_size=5))
    def test_a(s):
        pass

    corpus, mutants = _mutants(test_a, at_least=1)
    (nodes,) = corpus.fingerprints.values()
    # there's only one choice, so all of our other edits remove it
    lengths = {len(m[0]) - len(nodes[0].value) for m in mutants if m}
    assert {-1, 1} <= lengths


def test_mutant_is_empty_when_there_is_nothing_to_edit():
    @given(st.just(0))
    def test_a(n):
        pass

    corpus, mutants = _mutants(test_a, at_least=1, n=20)
    assert corpus.fingerprints
    assert set(mutants) == {()}

    empty = Corpus(HypofuzzDatabase(InMemoryExampleDatabase()), b"key")
    assert empty.mutant(Random(0)) == ()


class CustomError(Exception):
    pass


def test_fuzz_one_process_explain_mode():
    db = HypofuzzDatabase(InMemoryExampleDatabase())

    @given(st.integers(), st.integers())
    def test_fails(x, y):
        if x:
            raise CustomError(f"x={x}")

    fp = FuzzTarget.from_hypothesis_test(test_fails, database=db)
    fp._enter_fixtures()
    while not fp.has_found_failure:
        fp.run_one()

    assert fp.provider.status_counts_mutated[Status.INTERESTING] == 1
    failures = list(db.failures(state=FailureState.SHRUNK).fetch(fp.database_key))
    assert len(failures) == 1
    observation = db.failure_observations(state=FailureState.SHRUNK).fetch(
        fp.database_key, failures[0]
    )
    assert "CustomError" in observation.metadata.traceback
    expected = textwrap.dedent("""
    test_fails(
        x=1,
        y=0,  # or any other generated value
    )
    """).strip()
    assert observation.representation == expected


def test_observations_use_pytest_nodeid(tmp_path):
    code = """
    @given(st.integers())
    def test_abcd(n):
        pass
    """
    test_path, db_path = setup_test_code(tmp_path, code)
    db = HypofuzzDatabase(DirectoryBasedExampleDatabase(db_path))

    with fuzz(test_path):
        key = wait_for_test_key(db)
        wait_for(
            lambda: len(list(db.rolling_observations.fetch(key))) > 0, interval=0.1
        )
        assert all(
            observation.property == "test_a.py::test_abcd"
            for observation in db.rolling_observations.fetch(key)
        ), [obs.property for obs in db.rolling_observations.fetch(key)]


def test_raises_failed_fatally_in_enter_fixtures():
    @given(st.integers())
    def test_a(this_param_is_not_filled, n):
        pass

    target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    with pytest.raises(FailedFatally):
        target._enter_fixtures()
    assert target.failed_fatally


@pytest.mark.parametrize(
    "SkipException",
    [
        _pytest.outcomes.Skipped,
        unittest.SkipTest,
        pytest.param(Exception, marks=pytest.mark.xfail),
    ],
)
def test_fuzz_target_reraises_skip_exception(SkipException):
    # this isn't a great test, because it doesn't exercise our logic inside
    # FuzzWorker for saving skip exception observation, or we stop fuzzing a
    # FuzzTarget which finds a skip exception.
    @given(st.integers())
    def test_a(n):
        raise SkipException

    target = FuzzTarget.from_hypothesis_test(
        test_a, database=HypofuzzDatabase(InMemoryExampleDatabase())
    )
    target._enter_fixtures()
    with pytest.raises(SkipException):
        target.run_one()


def test_failure_is_never_missing_while_it_moves_to_shrunk(monkeypatch):
    @given(st.integers())
    def test_a(n):
        raise AssertionError

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test_a, database=db)
    unshrunk = db.failures(state=FailureState.UNSHRUNK)
    shrunk = db.failures(state=FailureState.SHRUNK)

    def delete(key, choices):
        assert list(shrunk.fetch(key))
        raise KeyboardInterrupt

    monkeypatch.setattr(unshrunk, "delete", delete)
    target._enter_fixtures()
    with pytest.raises(KeyboardInterrupt):
        target.run_one()
    target._exit_fixtures()
    assert list(shrunk.fetch(target.database_key))


def test_stops_shrinking_at_the_timeout(monkeypatch):
    monkeypatch.setattr(hypofuzz, "SHRINK_TIMEOUT", 0)

    @given(st.integers())
    def test_a(n):
        assert n < 1000

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test_a, database=db)
    target._enter_fixtures()
    target.run_one()
    target.provider._choices_queue.clear()
    target.provider._enqueue(QueuePriority.COVERING, (123456,))
    target.run_one()
    target._exit_fixtures()

    failures = db.failures(state=FailureState.SHRUNK)
    # we notice the timeout after at most one shrink, which can't reach the minimum
    found = list(failures.fetch(target.database_key))
    assert found
    assert all(n > 1000 for (n,) in found)


def test_error_after_interrupt_is_not_a_fatal_failure():
    @given(st.integers())
    def test_a(n):
        pass

    def interrupted(data):
        try:
            raise KeyboardInterrupt
        finally:
            raise ValueError("while cleaning up")

    db = HypofuzzDatabase(InMemoryExampleDatabase())
    target = FuzzTarget.from_hypothesis_test(test_a, database=db)
    target._enter_fixtures()
    target.state._execute_once_for_engine = interrupted
    with pytest.raises(KeyboardInterrupt):
        target.run_one()
    assert not target.failed_fatally
    assert db.fatal_failures.fetch(target.database_key) is None


def test_unittest_lifecycle():
    code = """
    from unittest import TestCase

    calls = []

    class Test(TestCase):
        @classmethod
        def setUpClass(cls):
            calls.append("setUpClass")

        @classmethod
        def tearDownClass(cls):
            calls.append("tearDownClass")

        def setUp(self):
            calls.append("setUp")

        def tearDown(self):
            calls.append("tearDown")

        @given(st.integers())
        def test_a(self, n):
            pass

    @given(st.integers())
    def test_b(n):
        pass
    """
    a, b = collect(code).fuzz_targets
    calls = a.test_fn.__globals__["calls"]
    worker = FuzzWorker(pytest_args=[], shared_state={})

    worker._switch_to_target(a)
    a.run_one()
    assert calls == ["setUpClass", "setUp"]
    worker._switch_to_target(b)
    assert calls == ["setUpClass", "setUp", "tearDown", "tearDownClass"]


def test_worker_keeps_targets_it_is_told_to_drop():
    code = """
    @given(st.integers())
    def test_a(n):
        pass

    @given(st.integers())
    def test_b(n):
        pass
    """
    a, b = collect(code).fuzz_targets
    worker = FuzzWorker(pytest_args=[], shared_state={})
    worker.collected_targets = {a.nodeid: a, b.nodeid: b}

    worker._update_targets([a.nodeid, b.nodeid])
    target = worker.targets[a.nodeid]
    worker._update_targets([b.nodeid])
    assert worker.targets.keys() == {b.nodeid}
    assert worker.dropped_targets == {a.nodeid: target}
    # if we pick it up again, we carry on from where we were
    worker._update_targets([a.nodeid, b.nodeid])
    assert worker.targets[a.nodeid] is target
    assert not worker.dropped_targets
