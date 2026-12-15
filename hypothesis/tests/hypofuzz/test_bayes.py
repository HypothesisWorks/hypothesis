# This file is part of Hypothesis, which may be found at
# https://github.com/HypothesisWorks/hypothesis/
#
# Copyright the Hypothesis Authors.
# Individual contributors are listed in AUTHORS.rst and the git log.
#
# This Source Code Form is subject to the terms of the Mozilla Public License,
# v. 2.0. If a copy of the MPL was not distributed with this file, You can
# obtain one at https://mozilla.org/MPL/2.0/.

from random import Random
from types import SimpleNamespace

import pytest

from hypothesis import given, note, strategies as st
from hypothesis.extra.hypofuzz.bayes import (
    MAX_COMMITMENT,
    BehaviorRate,
    Ewma,
    behaviors_per_input,
    behaviors_per_second,
    commitment,
    softmax,
    thompson_sample,
)


def mean(rate):
    # of the posterior, which is a Gamma distribution
    return (rate.prior_behaviors + rate.behaviors) / (rate.prior_seconds + rate.seconds)


observations = st.lists(
    st.tuples(st.integers(0, 100), st.floats(0, 1000)), min_size=1, max_size=20
)


def test_prior_mean():
    assert mean(BehaviorRate()) == 1
    assert mean(BehaviorRate(prior_behaviors=1, prior_seconds=5)) == 0.2


def test_evidence_is_weighted_by_recency():
    rate = BehaviorRate()
    rate.update(behaviors=8, seconds=4)
    assert mean(rate) == (1 + 8 / 2) / (1 + 4 / 2)
    rate.update(behaviors=0, seconds=4)
    assert mean(rate) == pytest.approx((1 + 8 / 4) / (1 + 8 / 2))


@given(observations, st.integers(2, 10))
def test_evidence_window_does_not_depend_on_how_often_we_update(observed, n):
    whole, parts = BehaviorRate(), BehaviorRate()
    for _, seconds in observed:
        whole.update(behaviors=0, seconds=seconds)
        for _ in range(n):
            parts.update(behaviors=0, seconds=seconds / n)
    assert whole.seconds == pytest.approx(parts.seconds)
    assert whole.seconds == pytest.approx(whole.total_seconds / 2)


@given(observations)
def test_evidence_window_is_at_most_time_spent(observed):
    rate = BehaviorRate()
    for behaviors, seconds in observed:
        rate.update(behaviors=behaviors, seconds=seconds)
    total = sum(seconds for _, seconds in observed)
    assert rate.total_seconds == pytest.approx(total)
    assert 0 <= rate.seconds <= total + 1e-6
    assert mean(rate) >= 0


@given(observations, st.randoms(use_true_random=False))
def test_samples_are_positive_rates(observed, random):
    rate = BehaviorRate()
    for behaviors, seconds in observed:
        rate.update(behaviors=behaviors, seconds=seconds)
    assert rate.sample(random) >= 0


def choose(rates, random, *, incumbent=None, cost=0.0, n=1000):
    names = list(rates)
    return [
        thompson_sample(
            names,
            [rates[name].sample(random) for name in names],
            costs=[0.0 if name == incumbent else cost for name in names],
            horizon=10,
        )
        for _ in range(n)
    ]


def observed(*, behaviors, seconds):
    rate = BehaviorRate()
    rate.update(behaviors=behaviors, seconds=seconds)
    return rate


def test_thompson_sampling_prefers_the_better_source_but_explores():
    rates = {
        "good": observed(behaviors=40, seconds=20),
        "bad": observed(behaviors=10, seconds=20),
    }
    assert 900 < choose(rates, Random(0)).count("good") < 1000


def test_thompson_sampling_tries_sources_we_know_little_about():
    rates = {"known": observed(behaviors=20, seconds=200), "unknown": BehaviorRate()}
    assert choose(rates, Random(0)).count("unknown") > 500


def test_switch_cost_keeps_us_on_the_incumbent():
    rates = {
        "a": observed(behaviors=20, seconds=20),
        "b": observed(behaviors=20, seconds=20),
    }
    free = choose(rates, Random(0), incumbent="a")
    assert 400 < free.count("a") < 600
    costly = choose(rates, Random(0), incumbent="a", cost=3)
    assert costly.count("a") > free.count("a") + 100
    # but not when the alternative is much better
    rates["b"] = observed(behaviors=200, seconds=20)
    assert choose(rates, Random(0), incumbent="a", cost=3).count("b") > 990


def test_never_switch_if_it_would_take_the_whole_horizon():
    rates = {"a": observed(behaviors=1, seconds=100), "b": BehaviorRate()}
    assert set(choose(rates, Random(0), incumbent="a", cost=10)) == {"a"}


def test_ewma_is_a_running_average():
    cost = Ewma()
    assert not cost.observed
    cost.update(1)
    assert cost.seconds == 1
    cost.update(2)
    assert cost.seconds == pytest.approx(1.2)


@given(st.floats(0.001, 100), st.floats(1, 1e6))
def test_commitment_minimises_time_lost(switch_cost, age):
    def lost(d):
        # to switching, and to our option's rate drifting while we stay on it
        return switch_cost / d + d / age

    best = commitment(switch_cost=switch_cost, age=age)
    assert lost(best) <= lost(best * 0.9)
    if best < MAX_COMMITMENT * switch_cost:
        assert lost(best) <= lost(best * 1.1)


def test_commitment_is_capped():
    assert commitment(switch_cost=1, age=100) == 10
    assert commitment(switch_cost=1, age=1e9) == MAX_COMMITMENT
    assert commitment(switch_cost=0.01, age=1e9) == MAX_COMMITMENT * 0.01


def test_observe_takes_running_totals():
    whole, parts = BehaviorRate(), BehaviorRate()
    whole.update(behaviors=3, seconds=10)
    whole.update(behaviors=2, seconds=5)
    parts.observe(3, 10)
    parts.observe(5, 15)
    assert mean(parts) == mean(whole)
    assert parts.total_seconds == 15


@given(st.lists(st.floats(min_value=0, allow_nan=False, allow_infinity=False)))
def test_softmax(values):
    softmaxed = softmax(values)
    note(f"{softmaxed=}")
    assert all(0 <= v <= 1 for v in softmaxed)

    # check that softmax preserves ordering
    for i in range(len(values) - 1):
        if values[i] == values[i + 1]:
            assert softmaxed[i] == softmaxed[i + 1]
        if values[i] < values[i + 1]:
            # note <= and not < here, since softmax may round down small
            # differences in values to 0
            assert softmaxed[i] <= softmaxed[i + 1]
        if values[i] > values[i + 1]:
            assert softmaxed[i] >= softmaxed[i + 1]

    if values:
        assert sum(softmaxed) == pytest.approx(1)


def test_behavior_estimators():
    def target(*, since, ninputs=100, elapsed_time=10):
        provider = SimpleNamespace(
            since_new_behavior=since, ninputs=ninputs, elapsed_time=elapsed_time
        )
        return SimpleNamespace(provider=provider)

    assert behaviors_per_input(target(since=0)) == 1
    assert behaviors_per_input(target(since=4)) == 0.25
    assert behaviors_per_second(target(since=4)) == 2.5
    # we haven't run it yet
    assert behaviors_per_second(target(since=0, ninputs=0, elapsed_time=0)) == 1
